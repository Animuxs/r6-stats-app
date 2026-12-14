// Checks for unzip.js, on zips scripts/test_browser_workspace.py makes: node browser/test_unzip.cjs <folder>
// good.zip holds what expected.json lists; every other .zip there is broken or lies about a size, and must be refused.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
require('./unzip.js');
const {entries} = globalThis.R6Unzip;

async function main(folder) {
  const read = name => new Blob([fs.readFileSync(path.join(folder, name))]);
  const expected = JSON.parse(fs.readFileSync(path.join(folder, 'expected.json'), 'utf8'));
  const found = await entries(read('good.zip'));
  assert.deepEqual(found.map(e => [e.name, e.dir, e.size]), expected.map(e => [e.name, e.dir, e.size]));
  for (const [i, entry] of found.entries()) {
    if (entry.dir) continue;
    const text = Buffer.from(await (await entry.blob()).arrayBuffer()).toString('utf8');
    assert.equal(text, expected[i].text, entry.name);
  }
  const broken = fs.readdirSync(folder).filter(name => name.endsWith('.zip') && name !== 'good.zip').sort();
  assert.ok(broken.length > 0);
  for (const name of broken) {
    await assert.rejects(async () => {
      for (const entry of await entries(read(name))) if (!entry.dir) await entry.blob();
    }, Error, name);
  }
  console.log(`unzip.js read good.zip and refused ${broken.length} broken zips.`);
}

main(process.argv[2]).catch(error => { console.error(error); process.exit(1); });
