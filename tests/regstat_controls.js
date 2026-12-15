// Deterministic kiosk state checks. Run: node tests/regstat_controls.js
// Python supplies the exact current product script; there are no browser packages.
'use strict';
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '..', 'platelog', 'regstat.py'), 'utf8');
const script = source.split('SCRIPT = r"""')[1].split('"""')[0];
const css = source.split('CSS = """')[1].split('"""')[0];
assert(script && css, 'Read the exact kiosk script and CSS from the product');

class Element {
  constructor() { this.textContent = ''; this.className = ''; this.hidden = false; this.events = {}; }
  addEventListener(name, callback) { this.events[name] = callback; }
  set innerHTML(_) { throw new Error('Vehicle text must not be inserted as HTML'); }
}

const elements = Object.fromEntries(['regstat-config', 'regstat-box', 'vehicle-registration',
  'registration-status', 'person-name', 'person-psf', 'connection-status', 'enable-sound',
  'sound-status', 'sign-in'].map(name => [name, new Element()]));
elements['regstat-config'].textContent = JSON.stringify({camera:'entry', api:'/api/regstat/entry', flash:true, sound:true});
const documentEvents = {}, windowEvents = {}, timers = new Map(), intervals = new Map();
let clock = 0, timerId = 0, gesture = false, tones = 0, requestCount = 0, fetchImplementation;
const document = { hidden:false, querySelector(selector) { return elements[selector.slice(1)]; },
  addEventListener(name, callback) { documentEvents[name] = callback; } };
class AudioContext {
  constructor() { this.state = 'suspended'; this.currentTime = 0; this.destination = {}; }
  async resume() { if (!gesture) throw new Error('Browser gesture required'); this.state = 'running'; }
  createOscillator() { return {frequency:{setValueAtTime(){},exponentialRampToValueAtTime(){}},
    connect(){},start(){tones++;},stop(){}}; }
  createGain() { return {gain:{setValueAtTime(){},exponentialRampToValueAtTime(){}},connect(){}}; }
}
const window = {AudioContext, addEventListener(name, callback) { windowEvents[name] = callback; }};
let resolveFirst;
fetchImplementation = () => new Promise(resolve => { resolveFirst = resolve; });
const context = {window, document, AbortController, performance:{now:() => clock},
  setTimeout(callback, ms) { const id=++timerId;timers.set(id,{callback,ms});return id; },
  clearTimeout(id) { timers.delete(id); },
  setInterval(callback, ms) { const id=++timerId;intervals.set(id,{callback,ms});return id; },
  clearInterval(id) { intervals.delete(id); },
  fetch(url, options) { requestCount++;assert.equal(url,'/api/regstat/entry');
    assert.equal(options.cache,'no-store');assert.equal(options.credentials,'same-origin');
    return fetchImplementation(url, options); }};
const revision = 'e'.repeat(32), serverNow = 1_800_000_000_000;
function response(vehicle = null, overrides = {}) {
  return {camera:'entry',server_now_ms:serverNow,settings_revision:revision,hold_seconds:30,
    flash:true,sound:true,state:vehicle?'vehicle':'waiting',vehicle,...overrides};
}
function vehicle(status, id = 'a'.repeat(32), overrides = {}) {
  return {id,plate:'EXAMPLE1',status,name:'Synthetic person',psf:'001',received_ms:serverNow,...overrides};
}
const ok = data => ({ok:true,status:200,json:async()=>data});
const settle = () => new Promise(resolve => setImmediate(resolve));
async function poll(data, statusCode = 200) {
  fetchImplementation = async () => statusCode === 200 ? ok(data) : {ok:false,status:statusCode};
  const timer = [...timers].find(([,value]) => value.ms === 1000);
  assert(timer, 'The next poll is scheduled after the previous one finishes');
  timers.delete(timer[0]);timer[1].callback();await settle();
}
function neutral(expected) {
  assert.equal(elements['registration-status'].textContent,expected);
  assert.equal(elements['vehicle-registration'].textContent,'—');
  assert.equal(elements['person-name'].textContent,'—');assert.equal(elements['person-psf'].textContent,'—');
  assert.equal(elements['regstat-box'].className,'regstat-box');
}

(async () => {
  vm.runInNewContext(script, context);
  assert.equal(requestCount,1);
  documentEvents.visibilitychange();documentEvents.visibilitychange();
  assert.equal(requestCount,1,'Visibility changes cannot overlap an in-flight poll');
  resolveFirst(ok(response(vehicle('registered', 'a'.repeat(32), {name:'<img src=x onerror=alert(1)>'}))));
  await settle();
  assert.equal(elements['regstat-box'].className,'regstat-box registered');
  assert.equal(elements['registration-status'].textContent,'Site Registered');
  assert.equal(elements['person-name'].textContent,'<img src=x onerror=alert(1)>');
  assert.equal(elements['enable-sound'].hidden,false,'Blocked autoplay shows a gesture button');
  assert.equal(tones,0);

  await poll(response(vehicle('unregistered','b'.repeat(32))));
  assert.equal(elements['registration-status'].textContent,'Site Unregistered');
  assert.equal(elements['regstat-box'].className,'regstat-box alert flashing');
  assert.equal(tones,0,'Red status does not bypass the autoplay restriction');
  gesture=true;await elements['enable-sound'].events.click();await settle();
  assert.equal(elements['enable-sound'].hidden,true);assert.equal(tones,2,'One short two-part tone is played');
  await poll(response(vehicle('unregistered','b'.repeat(32),{plate:'CORRECTED1'})));
  assert.equal(elements['vehicle-registration'].textContent,'CORRECTED1');
  assert.equal(tones,2,'An Update packet for the same passage does not repeat the tone');

  await poll(response(vehicle('offboarded','c'.repeat(32))));
  assert.equal(elements['registration-status'].textContent,'Offboarded User');assert.equal(tones,4);
  await poll(response(vehicle('blacklisted','d'.repeat(32)),{flash:false}));
  assert.equal(elements['registration-status'].textContent,'Blacklisted');
  assert.equal(elements['regstat-box'].className,'regstat-box alert');assert.equal(tones,6);
  await poll(response(vehicle('registered','f'.repeat(32))));
  assert.equal(elements['regstat-box'].className,'regstat-box registered');assert.equal(tones,6);

  clock += 30_001;[...intervals.values()].find(value=>value.ms===250).callback();
  neutral('Waiting for vehicle');
  await poll(response(vehicle('registered')));
  fetchImplementation=async()=>{throw new Error('Synthetic network failure');};
  const timer=[...timers].find(([,value])=>value.ms===1000);timers.delete(timer[0]);timer[1].callback();await settle();
  neutral('Connection lost');assert.match(elements['connection-status'].textContent,/Reconnecting/);

  await poll(response(vehicle('registered')));await poll(null,401);
  neutral('Sign in required');assert.equal(elements['sign-in'].hidden,false);
  await poll(null,404);neutral('Screen unavailable');assert.equal(elements['sign-in'].hidden,true);
  await poll(response(vehicle('registered')));await poll(response(vehicle('registered'),{camera:'exit'}));
  neutral('Connection lost');
  for(const bad of [response(vehicle('constructor')),response(vehicle('registered'),{settings_revision:'bad'}),
      response(vehicle('registered'),{hold_seconds:0}),response(vehicle('registered'),{vehicle:{status:'registered'}})]) {
    await poll(bad);neutral('Connection lost');
  }
  await poll(response(vehicle('unregistered','9'.repeat(32)),{sound:false}));
  assert.equal(elements['enable-sound'].hidden,true);assert.equal(elements['sound-status'].textContent,'Sound off');
  assert.equal(tones,6);
  await poll(response());neutral('Waiting for vehicle');
  assert.match(css, /prefers-reduced-motion:reduce/);assert.match(css, /animation:none/);
  windowEvents.pagehide();assert.equal(timers.size,0);assert.equal(intervals.size,0);
  console.log('REGSTAT controls passed: camera isolation, status transitions, expiry, error/login clearing, autoplay and per-passage sound, serialized polling.');
})().catch(error => {console.error(error);process.exitCode=1;});
