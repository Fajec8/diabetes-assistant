// Offline browser-helper checks. No network or database.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const page = fs.readFileSync('app/static/shadow.html', 'utf8');
const section = page.split('// SHADOW_RECENT_DOSES_V1 — separate')[1].split('// END SHADOW_RECENT_DOSES_V1')[0];
const code = '// SHADOW_RECENT_DOSES_V1 — separate' + section;
const moment = '2026-01-01T12:00:00.000Z';
const els = new Map();
function el() { return {value:'', dataset:{}, textContent:'', classList:{add(){},remove(){},contains(){return false;},toggle(){}},
    addEventListener(type, cb){this[type]=cb;}, replaceChildren(){}, appendChild(){}}; }
const rows=[];
function makeRow(u,t){
    const fields={'.rapidAt':{value:t,focus(){}},'.rapidUnits':{value:u},'.rapid-dose-title':{textContent:''}};
    return {dataset:{},querySelector:k=>fields[k]};
}
function byId(id){if(!els.has(id))els.set(id,el());return els.get(id);}
byId('decisionAt').value=moment;
byId('rapidDoseList').querySelectorAll=()=>rows;
const context=vm.createContext({byId,revisionMode:null,displayedSession:null, toIso:x=>x||null,
    revisionLocalTime:x=>x, addRapidDoseRow:(u,t)=>{const row=makeRow(u,t);rows.push(row);byId('rapidDoseList').lastElementChild=row;},
    confirm:()=>true, console});
vm.runInContext(code,context);
const run=x=>vm.runInContext(x,context);
assert.equal(run(`recentDoseInWindow('2026-01-01T09:00:00Z','${moment}')`),true);
assert.equal(run(`recentDoseInWindow('2026-01-01T08:59:59Z','${moment}')`),false);
assert.equal(run(`recentDoseInWindow('2026-01-01T12:00:01Z','${moment}')`),false);
assert.equal(run(`recentDoseAppend(2,'2026-01-01T11:00:00Z')`),true);
assert.equal(rows.length,1);
assert.equal(run(`recentDoseAppend(2,'2026-01-01T11:00:00Z')`),false);
assert.equal(run(`recentDoseAppend(3,'2026-01-01T11:00:30Z')`),false);
assert.equal(run(`recentDoseAppend(3,'2026-01-01T12:00:30Z')`),false);
assert.equal(run(`recentDoseAppend(4,null)`),true);
assert.equal(rows[1].querySelector('.rapidAt').value,'');
assert.equal(run(`recentDoseAppend(5,null)`),false);
run('revisionMode="situation"');
assert.equal(run(`recentDoseAppend(4,'2026-01-01T11:20:00Z')`),false);
run('revisionMode=null; displayedSession={id:"active"}');
assert.equal(run(`recentDoseAppend(4,'2026-01-01T11:20:00Z')`),false);
console.log('PASS: 3h window, future guard, duplicate guard, plan time remains blank, draft guard, revision/session guard.');
