import {timingSafeEqual} from 'node:crypto';
/* Free-tier, app-owned team workspace service. No external identity or email service.
 * Deploy separately; never put a database, code or session in the public repository.
 *
 * Workspaces are end-to-end encrypted (browser/team_crypto.js and migrations/0002_encrypted.sql): the
 * browser sends a hash of the team email, proofs derived from the PIN and recovery code, and ciphertext.
 * This service, and whoever runs it, can check a proof and store bytes, never read a team's data.
 * Workspaces from before encryption (the teams table) can only be read and moved into encrypted storage,
 * which deletes the old row; nothing new is ever stored readable.
 */
const encoder = new TextEncoder();
const now = () => Math.floor(Date.now()/1000);
const random = (bytes=24) => Array.from(crypto.getRandomValues(new Uint8Array(bytes)), b=>b.toString(16).padStart(2,'0')).join('');
const digest = async value => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',encoder.encode(value))),b=>b.toString(16).padStart(2,'0')).join('');
const same = (a,b) => timingSafeEqual(encoder.encode(a),encoder.encode(b));
class Problem extends Error { constructor(message,status=400){super(message);this.status=status;} }
const SESSION=43200, MAX_BODY=2_000_000, MAX_DATA=1_900_000, MAX_KEY=200; // D1 keeps up to 2 MB in a row
const ENVELOPE=/^v2\.[A-Za-z0-9_-]{16}\.[A-Za-z0-9_-]{22,}$/, HASH=/^[a-f0-9]{64}$/;
const UPDATE='Shared workspaces are now end-to-end encrypted. Reload the page, or download the browser edition again, to get the updated app.';

// Older workspaces were found by the address that made them; the first pilot grouped .edu addresses by
// domain (stored as "@csp.edu"), so those open for every address there.
const ADDRESS='Enter an email address, like captain@example.com. Any address works; only its format is checked.';
const EMAIL=/^[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$/;
export function email(value) {
  if(typeof value!=='string')throw new Problem(ADDRESS);
  value=value.trim().toLowerCase();
  if(value.length>254||!EMAIL.test(value))throw new Problem(ADDRESS);
  return value;
}
const legacy=address=>'@'+address.split('@')[1];

function hash(value,what){if(typeof value!=='string'||!HASH.test(value))throw new Problem(`Invalid ${what}.`);return value;}
function sealed(value,max,what){
  if(typeof value!=='string'||value.length>max||!ENVELOPE.test(value))throw new Problem(`The ${what} must arrive encrypted. ${UPDATE}`);
  return value;
}
const data=value=>{if(typeof value==='string'&&value.length>MAX_DATA)throw new Problem('The encrypted shared workspace is over the 1.9 MB limit. Keep a local backup and fewer confirmed matches.',413);return sealed(value,MAX_DATA,'workspace');};
/** An encrypted workspace's credentials and contents, checked for shape only: they can't be read here. */
function vault(input){
  return {account:hash(input.account,'team'),proof:hash(input.proof,'PIN proof'),recovery:hash(input.recovery_proof,'recovery proof'),
    key_pin:sealed(input.key_pin,MAX_KEY,'team key'),key_recovery:sealed(input.key_recovery,MAX_KEY,'team key'),data:data(input.data)};
}
async function body(request){
  if(Number(request.headers.get('content-length')||0)>MAX_BODY)throw new Problem('Request too large.',413);
  const reader=request.body?.getReader();if(!reader)throw new Problem('JSON body required.');
  let size=0,chunks=[];
  while(true){const {done,value}=await reader.read();if(done)break;size+=value.byteLength;if(size>MAX_BODY){await reader.cancel();throw new Problem('Request too large.',413);}chunks.push(value);}
  const bytes=new Uint8Array(size);let offset=0;for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.length;}
  let parsed;try{parsed=JSON.parse(new TextDecoder().decode(bytes));}catch{throw new Problem('Invalid JSON.');}
  if(!parsed||typeof parsed!=='object'||Array.isArray(parsed))throw new Problem('JSON body required.');
  return parsed;
}
/** Expired counters and sessions go as soon as they're stale, so nothing about a visit outlives its window. */
async function sweep(db){
  const timestamp=now();
  await db.batch([db.prepare('DELETE FROM attempts WHERE until<=?').bind(timestamp),
    db.prepare('DELETE FROM vault_sessions WHERE expires<=?').bind(timestamp),db.prepare('DELETE FROM sessions WHERE expires<=?').bind(timestamp)]);
}
async function limit(db,key,max=10){
  const row=await db.prepare('INSERT INTO attempts(key,count,until) VALUES(?,1,?) ON CONFLICT(key) DO UPDATE SET count=count+1 RETURNING count').bind(key,now()+900).first();
  if(row.count>max)throw new Problem('Too many attempts. Try again in 15 minutes.',429);
}
const bearer=request=>{
  const token=request.headers.get('authorization')?.match(/^Bearer ([a-f0-9]{64})$/)?.[1];
  if(!token)throw new Problem('Sign in to the team workspace.',401);
  return digest(token);
};
async function legacyTeam(request,db){
  const hashed=await bearer(request);
  const row=await db.prepare('SELECT t.* FROM teams t JOIN sessions s ON s.team=t.id WHERE s.token=? AND s.expires>?').bind(hashed,now()).first();
  if(!row)throw new Problem('Session expired. Sign in again.',401);
  return {...row,session:hashed};
}
async function signedIn(request,db){
  const hashed=await bearer(request);
  const row=await db.prepare('SELECT v.account,v.revision,v.data FROM vaults v JOIN vault_sessions s ON s.account=v.account WHERE s.token=? AND s.expires>?').bind(hashed,now()).first();
  if(!row)throw new Problem('Session expired. Sign in again.',401);
  return {...row,session:hashed};
}
/** The vault row for `account` and whether `proof` matches the column `which` (in constant time, found or not). */
async function check(db,account,proof,which){
  const row=await db.prepare('SELECT * FROM vaults WHERE account=?').bind(account).first();
  const valid=same(await digest(account+':'+proof),row?row[which]:'0'.repeat(64));
  if(!row||!valid)throw new Problem('Invalid team email or team credentials.',401);
  return row;
}
const insertVault=(db,v)=>db.prepare('INSERT INTO vaults(account,proof_hash,recovery_hash,key_pin,key_recovery,data) SELECT ?,?,?,?,?,? WHERE NOT EXISTS(SELECT 1 FROM vaults WHERE account=?)');

async function encrypted(path,request,db,client){
  if(path==='/vault/create'&&request.method==='POST'){
    await sweep(db);await limit(db,'create:'+client,3);const v=vault(await body(request));
    const inserted=await insertVault(db,v).bind(v.account,await digest(v.account+':'+v.proof),await digest(v.account+':'+v.recovery),v.key_pin,v.key_recovery,v.data,v.account).run();
    if(!inserted.meta.changes)throw new Problem('This team email already has a workspace. Ask its captain for the PIN, or use the saved recovery code.',409);
    return [{revision:0},201];
  }
  if(['/vault/login','/vault/recover','/vault/rekey'].includes(path)&&request.method==='POST'){
    const input=await body(request),account=hash(input.account,'team');
    await sweep(db);await limit(db,'ip:'+client);await limit(db,'team:'+account);
    if(path==='/vault/login'){
      const row=await check(db,account,hash(input.proof,'PIN proof'),'proof_hash');
      const token=random(32);
      const inserted=await db.prepare('INSERT INTO vault_sessions(token,account,expires) SELECT ?,account,? FROM vaults WHERE account=? AND proof_hash=?').bind(await digest(token),now()+SESSION,account,row.proof_hash).run();
      if(!inserted.meta.changes)throw new Problem('Team PIN changed. Sign in again.',401);
      return [{token,expires:now()+SESSION,key_pin:row.key_pin}];
    }
    const old=hash(path==='/vault/recover'?input.recovery_proof:input.old_recovery_proof,'recovery proof');
    const row=await check(db,account,old,'recovery_hash');
    if(path==='/vault/recover')return [{key_recovery:row.key_recovery}];
    const proof=hash(input.proof,'PIN proof'),recovery=hash(input.recovery_proof,'recovery proof');
    const key_pin=sealed(input.key_pin,MAX_KEY,'team key'),key_recovery=sealed(input.key_recovery,MAX_KEY,'team key');
    const fresh=await digest(account+':'+recovery);
    const changed=await db.batch([
      db.prepare('UPDATE vaults SET proof_hash=?,recovery_hash=?,key_pin=?,key_recovery=? WHERE account=? AND recovery_hash=?').bind(await digest(account+':'+proof),fresh,key_pin,key_recovery,account,row.recovery_hash),
      db.prepare('DELETE FROM vault_sessions WHERE account=? AND EXISTS(SELECT 1 FROM vaults WHERE account=? AND recovery_hash=?)').bind(account,account,fresh),
    ]);
    if(!changed[0].meta.changes)throw new Problem('Recovery code already used.',409);
    return [{ok:true}];
  }
  if(path==='/vault/upgrade'&&request.method==='POST'){
    // An older, readable workspace moves into encrypted storage, and the readable copy is deleted with it.
    const team=await legacyTeam(request,db),v=vault(await body(request)),proof=await digest(v.account+':'+v.proof);
    const moved=await db.batch([
      insertVault(db,v).bind(v.account,proof,await digest(v.account+':'+v.recovery),v.key_pin,v.key_recovery,v.data,v.account),
      db.prepare('DELETE FROM sessions WHERE team=? AND EXISTS(SELECT 1 FROM vaults WHERE account=? AND proof_hash=?)').bind(team.id,v.account,proof),
      db.prepare('DELETE FROM teams WHERE id=? AND EXISTS(SELECT 1 FROM vaults WHERE account=? AND proof_hash=?)').bind(team.id,v.account,proof),
    ]);
    if(!moved[0].meta.changes)throw new Problem('This team email already has an encrypted workspace. Sign in with its PIN instead.',409);
    return [{revision:0},201];
  }
  const team=await signedIn(request,db);
  if(path==='/vault'&&request.method==='GET')return [{revision:team.revision,data:team.data}];
  if(path==='/vault'&&request.method==='PUT'){
    const input=await body(request);
    if(!Number.isSafeInteger(input.revision)||input.revision<0)throw new Problem('Workspace revision required.');
    // Recheck the session inside the write, including logout/recovery racing a request.
    const result=await db.prepare('UPDATE vaults SET data=?,revision=revision+1 WHERE account=? AND revision=? AND EXISTS(SELECT 1 FROM vault_sessions WHERE token=? AND account=vaults.account AND expires>?)').bind(data(input.data),team.account,input.revision,team.session,now()).run();
    if(!result.meta.changes)throw new Problem('Session changed or a teammate saved first. Keep a backup, then refresh before saving.',409);
    return [{revision:input.revision+1}];
  }
  if(path==='/vault/logout'&&request.method==='POST'){
    await db.prepare('DELETE FROM vault_sessions WHERE token=?').bind(team.session).run();return [{ok:true}];
  }
  if(path==='/vault/delete'&&request.method==='POST'){
    await db.batch([db.prepare('DELETE FROM vault_sessions WHERE account=?').bind(team.account),db.prepare('DELETE FROM vaults WHERE account=?').bind(team.account)]);
    return [{ok:true}];
  }
  return null;
}
async function older(path,request,db,client){
  if(path==='/create'||(path==='/workspace'&&request.method==='PUT'))throw new Problem(UPDATE,410);
  if((path==='/login'||path==='/recover')&&request.method==='POST'){
    const input=await body(request),address=email(input.email);
    await sweep(db);await limit(db,'ip:'+client);await limit(db,'email:'+await digest(address));
    const row=await db.prepare('SELECT id,code_hash,recovery_hash FROM teams WHERE email IN (?,?) ORDER BY email=? DESC LIMIT 1').bind(address,legacy(address),address).first();
    const secret=path==='/login'?input.code:input.recovery;
    const hashed=await digest((row?.id||'missing')+':'+(typeof secret==='string'&&secret.length<=256?secret:''));
    const valid=same(hashed,row?(path==='/login'?row.code_hash:row.recovery_hash):'0'.repeat(64));
    if(!row||!valid)throw new Problem('Invalid email or team credentials.',401);
    if(path==='/recover'){
      const code=random(12),recovery=random(24);
      const changed=await db.batch([
        db.prepare('UPDATE teams SET code_hash=?,recovery_hash=? WHERE id=? AND recovery_hash=?').bind(await digest(row.id+':'+code),await digest(row.id+':'+recovery),row.id,hashed),
        db.prepare('DELETE FROM sessions WHERE team=? AND EXISTS(SELECT 1 FROM teams WHERE id=? AND recovery_hash=?)').bind(row.id,row.id,await digest(row.id+':'+recovery))
      ]);
      if(!changed[0].meta.changes)throw new Problem('Recovery code already used.',409);
      return [{code,recovery}];
    }
    const token=random(32);
    const inserted=await db.prepare('INSERT INTO sessions(token,team,expires) SELECT ?,id,? FROM teams WHERE id=? AND code_hash=?').bind(await digest(token),now()+SESSION,row.id,hashed).run();
    if(!inserted.meta.changes)throw new Problem('Team code changed. Sign in again.',401);
    return [{token,expires:now()+SESSION}];
  }
  const team=await legacyTeam(request,db);
  if(path==='/logout'&&request.method==='POST'){await db.prepare('DELETE FROM sessions WHERE token=?').bind(team.session).run();return [{ok:true}];}
  if(path==='/workspace'&&request.method==='GET')return [{name:team.name,revision:team.revision,workspace:JSON.parse(team.workspace)}];
  return null;
}
export default {
  async fetch(request,env){
    const url=new URL(request.url), path=url.pathname;
    // Native/standalone file origins are opaque. Only explicit bearer requests can read data;
    // cookies are neither accepted nor issued, so arbitrary origins cannot borrow a login.
    const headers={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'Authorization, Content-Type','Access-Control-Allow-Methods':'GET, POST, PUT, OPTIONS','Cache-Control':'no-store','Content-Type':'application/json','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer'};
    const json=(value,status=200)=>new Response(JSON.stringify(value),{status,headers});
    if(url.protocol!=='https:'&&!['localhost','127.0.0.1','[::1]'].includes(url.hostname))return json({error:'HTTPS required.'},400);
    if(request.method==='OPTIONS')return new Response(null,{status:204,headers});
    try{
      if(path==='/health'&&request.method==='GET')return json({service:'r6-team-workspace',version:2,encrypted:true,maxWorkspaceBytes:MAX_DATA});
      if(request.method==='GET'&&!['/workspace','/vault'].includes(path)&&env.ASSETS)return env.ASSETS.fetch(request);
      const db=env.DB;
      // Only a hash of the address, for rate limits, and its counter is deleted 15 minutes later.
      const client=await digest(request.headers.get('CF-Connecting-IP')||'local');
      const answer=await (path==='/vault'||path.startsWith('/vault/')?encrypted:older)(path,request,db,client);
      return answer?json(...answer):json({error:'Route not found.'},404);
    }catch(error){
      if(!(error instanceof Problem))console.error(JSON.stringify({event:'team_service_failure',status:503}));// never a path, address or body
      return json({error:error instanceof Problem?error.message:'Team service unavailable. Try again later.'},error instanceof Problem?error.status:503);
    }
  }
};
