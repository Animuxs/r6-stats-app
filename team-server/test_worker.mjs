import {DatabaseSync} from 'node:sqlite';
import {readFileSync,readdirSync} from 'node:fs';
import {createHash} from 'node:crypto';
import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import worker from './worker.mjs';
const vault=createRequire(import.meta.url)('../browser/team_crypto.js');
const sql=new DatabaseSync(':memory:');
const migrations=new URL('./migrations/',import.meta.url);
for(const name of readdirSync(migrations).sort())sql.exec(readFileSync(new URL(name,migrations),'utf8'));
const DB={prepare(query){return {values:[],bind(...values){this.values=values;return this;},async first(){return sql.prepare(query).get(...this.values)||null;},async run(){const r=sql.prepare(query).run(...this.values);return {meta:{changes:Number(r.changes)}};}};},async batch(items){sql.exec('BEGIN');try{const result=[];for(const item of items)result.push(await item.run());sql.exec('COMMIT');return result;}catch(e){sql.exec('ROLLBACK');throw e;}}};
let address=0;
async function call(path,method='GET',data=null,token=null){
  const response=await worker.fetch(new Request('https://test.example'+path,{method,headers:{'CF-Connecting-IP':'127.0.0.'+(++address),...(data?{'Content-Type':'application/json'}:{}),...(token?{Authorization:'Bearer '+token}:{})},...(data?{body:JSON.stringify(data)}:{})}),{DB});
  return {status:response.status,...await response.json()};
}
const dump=()=>JSON.stringify(Object.fromEntries(['teams','sessions','vaults','vault_sessions','attempts'].map(t=>[t,sql.prepare(`SELECT * FROM ${t}`).all()])));
const sha=text=>createHash('sha256').update(text).digest('hex');
/** Sign in the way the browser does: the proof goes to the server, the key it returns opens here. */
async function signIn(email,pin){
  const creds=await vault.credentials(email,pin),result=await call('/vault/login','POST',{account:creds.account,proof:creds.proof});
  if(result.status!==200)return result;
  return {...result,account:creds.account,key:await vault.open(creds,result.key_pin,'pin')};
}
const read=async session=>{const r=await call('/vault','GET',null,session.token);return {...r,value:r.status===200?await vault.decrypt(session.account,session.key,r.data):null};};
const save=async(session,revision,value)=>call('/vault','PUT',{revision,data:await vault.encrypt(session.account,session.key,value)},session.token);

// A captain makes an encrypted workspace with any address; the PIN and recovery code are made in the browser.
const secret={name:'Night Owls Esports',workspace:{version:1,matches:[{key:'m1',players:['Kanto'],data:{players:[{username:'Kanto'}],rounds:[]}}],teams:{Varsity:['Kanto','Sens']},directory:[]}};
const made=await vault.create('Captain@Gmail.com',{name:secret.name,workspace:{}});
assert.match(made.pin,/^[a-f0-9]{24}$/);assert.match(made.recovery,/^[a-f0-9]{48}$/);
assert.equal((await call('/vault/create','POST',made.request)).status,201);
assert.equal((await call('/vault/create','POST',made.request)).status,409);// one workspace per team email
const a=await signIn('captain@gmail.com',made.pin),b=await signIn(' CAPTAIN@gmail.com ',made.pin);
assert.equal(a.status,200);assert.equal(b.status,200);assert.equal(a.key,made.key);
assert.deepEqual((await read(a)).value,{name:secret.name,workspace:{}});
assert.equal((await save(a,0,secret)).status,200);
const shared=await read(b);assert.equal(shared.revision,1);assert.deepEqual(shared.value,secret);
assert.equal((await save(b,0,{...secret,workspace:{}})).status,409);// a teammate saved first
assert.equal((await signIn('captain@gmail.com','0'.repeat(24))).status,401);
assert.equal((await signIn('other.captain@gmail.com',made.pin)).status,401);// one provider is many teams
assert.equal((await call('/vault')).status,401);
// The server can't read any of it: no address, team name, player, PIN, recovery code, key or session token.
const stored=dump();
for(const value of ['captain@gmail.com','gmail','Night Owls','Kanto','Sens','Varsity',made.pin,made.recovery,made.key,a.token,b.token])assert.ok(!stored.toLowerCase().includes(value.toLowerCase()),value);
// It also refuses anything that isn't encrypted, so a readable copy can't be stored by mistake.
assert.equal((await call('/vault','PUT',{revision:1,data:JSON.stringify(secret)},a.token)).status,400);
assert.equal((await call('/vault','PUT',{revision:1,data:{teams:{}}},a.token)).status,400);
assert.equal((await call('/vault/create','POST',{...made.request,account:sha('x'),data:JSON.stringify(secret)})).status,400);
assert.equal((await call('/vault','PUT',{revision:1,data:'v2.'+'A'.repeat(16)+'.'+'A'.repeat(1_900_000)},a.token)).status,413);
// Whoever holds the database can change the bytes, but the team notices instead of reading altered data.
sql.prepare('UPDATE vaults SET data=? WHERE account=?').run((await vault.encrypt(a.account,'1'.repeat(64),secret)),a.account);
await assert.rejects(read(a),/doesn't open|changed/);
assert.equal((await save(a,1,secret)).status,200);
// Logout ends one session; recovery opens the key with the recovery code, then sets a new PIN and code.
assert.equal((await call('/vault/logout','POST',{},b.token)).status,200);assert.equal((await call('/vault','GET',null,b.token)).status,401);
const lost=await vault.credentials('captain@gmail.com',made.recovery);
const opened=await call('/vault/recover','POST',{account:lost.account,recovery_proof:lost.proof});assert.equal(opened.status,200);
const key=await vault.open(lost,opened.key_recovery,'recovery');assert.equal(key,made.key);
const next=await vault.rekey(lost.account,key);
assert.equal((await call('/vault/rekey','POST',{account:lost.account,old_recovery_proof:lost.proof,...next.request})).status,200);
assert.equal((await call('/vault/rekey','POST',{account:lost.account,old_recovery_proof:lost.proof,...next.request})).status,401);// used once
assert.equal((await call('/vault','GET',null,a.token)).status,401);// every device signed out
assert.equal((await signIn('captain@gmail.com',made.pin)).status,401);
const fresh=await signIn('captain@gmail.com',next.pin);assert.equal(fresh.status,200);
assert.deepEqual((await read(fresh)).value,secret);// the same data, with the new PIN
for(const value of [next.pin,next.recovery,fresh.token])assert.ok(!dump().includes(value));
sql.prepare('UPDATE vault_sessions SET expires=0').run();assert.equal((await call('/vault','GET',null,fresh.token)).status,401);
// A team can delete its shared copy from the server entirely.
const again=await signIn('captain@gmail.com',next.pin);
assert.equal((await call('/vault/delete','POST',{},again.token)).status,200);
assert.equal(sql.prepare('SELECT COUNT(*) n FROM vaults').get().n,0);assert.equal(sql.prepare('SELECT COUNT(*) n FROM vault_sessions').get().n,0);
assert.equal((await signIn('captain@gmail.com',next.pin)).status,401);

// Older, readable workspaces: never written again, readable by their team, and moved into encrypted storage.
const pin='a'.repeat(24);
sql.prepare("INSERT INTO teams(id,email,name,code_hash,recovery_hash,workspace) VALUES('old1','coach@csp.edu','CSP',?,'x',?)").run(sha('old1:'+pin),JSON.stringify(secret.workspace));
sql.prepare("INSERT INTO teams(id,email,name,code_hash,recovery_hash) VALUES('legacy','@old.edu','Old',?,'x')").run(sha('legacy:pin'));
assert.equal((await call('/create','POST',{email:'new@team.gg',name:'New'})).status,410);
assert.equal((await call('/login','POST',{email:'anyone@old.edu',code:'pin'})).status,200);// a whole-domain pilot workspace
assert.equal((await call('/login','POST',{email:'anyone@new.edu',code:'pin'})).status,401);
const old=await call('/login','POST',{email:'coach@csp.edu',code:pin});assert.equal(old.status,200);
assert.equal((await call('/workspace','PUT',{revision:0,workspace:secret.workspace},old.token)).status,410);
const before=await call('/workspace','GET',null,old.token);assert.deepEqual(before.workspace,secret.workspace);
const moved=await vault.create('coach@csp.edu',{name:before.name,workspace:before.workspace});
assert.equal((await call('/vault/upgrade','POST',moved.request)).status,401);// needs the old login
assert.equal((await call('/vault/upgrade','POST',moved.request,old.token)).status,201);
assert.equal(sql.prepare("SELECT COUNT(*) n FROM teams WHERE id='old1'").get().n,0);// the readable copy is gone
assert.equal((await call('/workspace','GET',null,old.token)).status,401);
assert.deepEqual((await read(await signIn('coach@csp.edu',moved.pin))).value,{name:'CSP',workspace:secret.workspace});
for(const value of ['coach@csp.edu','"CSP"','Kanto'])assert.ok(!dump().includes(value),value);

// Rate limits, shapes, and nothing kept after its window.
for(let i=0;i<12;i++){const result=await call('/vault/login','POST',{account:sha('missing'),proof:sha('bad')});assert.equal(result.status,i<10?401:429);}
for(const bad of [{account:'x',proof:sha('p')},{account:sha('a'),proof:'nothex'},{}])assert.equal((await call('/vault/login','POST',bad)).status,400);
for(const bad of ['null','[]','5','"text"'])assert.equal((await worker.fetch(new Request('https://test.example/vault/login',{method:'POST',headers:{'CF-Connecting-IP':'127.0.0.'+(++address),'Content-Type':'application/json'},body:bad}),{DB})).status,400,bad);// JSON, but not an object
sql.prepare('UPDATE attempts SET until=0').run();
await call('/vault/login','POST',{account:sha('missing'),proof:sha('bad')});
assert.equal(sql.prepare('SELECT COUNT(*) n FROM attempts WHERE until=0').get().n,0);// expired counters are deleted
assert.equal((await call('/health')).encrypted,true);
assert.equal(vault.address(' Coach@Team.GG '),'coach@team.gg');
assert.throws(()=>vault.address('coach school.edu'));
console.log('Shared team service: end-to-end encryption (no address, name, player, PIN or key on the server), tamper detection, plaintext refused, sessions, stale saves, recovery and rekey, deletion, older workspaces moved and erased, rate limits and cleanup passed.');
