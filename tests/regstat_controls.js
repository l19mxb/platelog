// Deterministic checks of the actual REGSTAT script and shared PlateLog chimes.
// Run: node tests/regstat_controls.js [exported-regstat.js] [exported-regstat.css]
// No browser package, real audio, network, camera event or application data is used.
'use strict';
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '..', 'platelog', 'regstat.py'), 'utf8');
const audibleSource = fs.readFileSync(path.join(__dirname, '..', 'platelog', 'audible.py'), 'utf8');
const alarmSource = fs.readFileSync(path.join(__dirname, '..', 'platelog', 'alarms.py'), 'utf8');
const settleMs = Number(alarmSource.match(/^SETTLE_MS = ([\d_]+)$/m)[1].replaceAll('_',''));
function literal(text,name) {
  const match=text.match(new RegExp('^'+name+' = r?"""([\\s\\S]*?)"""','m'));
  assert(match,'Read the exact product constant: '+name);return match[1];
}
const factory=literal(audibleSource,'CHIME_FACTORY_JS');
const script=process.argv[2]?fs.readFileSync(process.argv[2],'utf8'):
  literal(source,'SCRIPT').replace('__PLATELOG_CHIME_FACTORY__',factory);
const css=process.argv[3]?fs.readFileSync(process.argv[3],'utf8'):literal(source,'CSS');
assert(script.includes(factory),'REGSTAT executes the actual shared main-page chime factory');
assert(!script.includes('__PLATELOG_CHIME_FACTORY__'),'No unresolved script placeholder');
assert.match(audibleSource,/\+\s*CHIME_FACTORY_JS\s*\+/,'The main page uses this same factory');
const revision='e'.repeat(32),serverNow=1_800_000_000_000;
const allowed={registered:true,unregistered:true,blacklisted:true};
const response=(vehicle=null,overrides={})=>({
  camera:'entry',server_now_ms:serverNow,settings_revision:revision,hold_seconds:30,
  flash:true,sound:true,audible_settings:{...allowed},has_registered_list:true,
  state:vehicle?'vehicle':'waiting',vehicle,...overrides
});
const vehicle=(status,id='a'.repeat(32),overrides={})=>({
  id,plate:'EXAMPLE1',status,name:'Synthetic person',psf:'001',received_ms:serverNow,...overrides
});
const ok=data=>({ok:true,status:200,json:async()=>data});
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function deferred() {
  let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};
}
class Element {
  constructor() {
    this.textContent='';this.className='';this.hidden=false;this.events={};this.attributes={};
    this.classList={
      add:(...names)=>{this.className=[...new Set([...this.className.split(/\s+/).filter(Boolean),...names])].join(' ');},
      remove:(...names)=>{this.className=this.className.split(/\s+/).filter(x=>!names.includes(x)).join(' ');},
      contains:name=>this.className.split(/\s+/).includes(name)
    };
  }
  addEventListener(name,callback){(this.events[name]??=[]).push(callback);}
  setAttribute(name,value){this.attributes[name]=String(value);}
  removeAttribute(name){delete this.attributes[name];}
  set innerHTML(_){throw Error('Vehicle text must never be inserted as HTML');}
}
function audioFixture(env) {
  const parameter=()=>({
    automation:[],
    setValueAtTime(value,at){this.automation.push({method:'set',value,at});},
    linearRampToValueAtTime(value,at){this.automation.push({method:'linear',value,at});},
    exponentialRampToValueAtTime(value,at){this.automation.push({method:'exponential',value,at});},
    setValueCurveAtTime(values,at,duration){this.automation.push({method:'curve',values:[...values],at,duration});}
  });
  return class AudioContext {
    constructor(){this.state='suspended';this.currentTime=0;this.destination={};env.audio=this;env.audioContexts=(env.audioContexts??0)+1;}
    async resume(){
      env.resumeCalls++;if(env.blocked&&!env.gesture)throw Error('Browser gesture required');
      if(env.pendingAutoplay&&!env.gesture)await new Promise(resolve=>env.blockedResumes.push(resolve));
      else if(env.pendingAutoplay)env.blockedResumes.splice(0).forEach(resolve=>resolve());
      if(env.resumeWait)await env.resumeWait.promise;
      this.state='running';
    }
    async suspend(){this.state='suspended';}
    createPeriodicWave(real,imag,options){return {real:[...real],imag:[...imag],options:{...options}};}
    createOscillator(){
      const osc={frequency:parameter(),starts:[],stops:[],connect(){},disconnect(){},
        setPeriodicWave(wave){this.wave=wave;this.type='custom';},
        start(at){this.starts.push(at);},
        stop(at){this.stops.push(at);if(at===undefined)this.onended?.();}
      };env.oscillators.push(osc);return osc;
    }
    createGain(){
      const gain={gain:parameter(),connect(){},disconnect(){}};env.gains.push(gain);return gain;
    }
  };
}
function trace(env,start=0){
  return env.oscillators.slice(start).map((osc,i)=>({
    type:osc.type,frequency:osc.frequency.value,automation:structuredClone(osc.frequency.automation),
    wave:osc.wave?structuredClone(osc.wave):null,starts:[...osc.starts],stops:[...osc.stops],
    gain:structuredClone(env.gains[start+i].gain.automation)
  }));
}
function expectedTone(status){
  const env={oscillators:[],gains:[],resumeCalls:0},Audio=audioFixture(env),audio=new Audio();audio.state='running';
  vm.runInNewContext(factory)(()=>audio).chime(status);
  const notes=trace(env),kind=status==='offboarded'?'unregistered':status;
  if(kind==='blacklisted'){
    assert.equal(notes.length,2);assert(notes.every(note=>note.type==='custom'));
    assert(notes.every(note=>note.automation[0].method==='curve'&&note.automation[0].values.length===301));
  }else{
    assert.deepEqual(notes.map(note=>note.type),Array(kind==='registered'?2:4).fill(kind==='registered'?'sine':'square'));
    assert.deepEqual(notes.map(note=>note.frequency),kind==='registered'?[660,880]:[880,1320,880,1320]);
  }
  return notes;
}
async function setup({initial=response(),initialDeferred=false,blocked=false,pendingAutoplay=false,supported=true,config={}}={}){
  const env={clock:0,gesture:false,blocked,pendingAutoplay,blockedResumes:[],resumeCalls:0,oscillators:[],gains:[],requests:[],
    elements:Object.fromEntries(['regstat-config','regstat-screen','regstat-box','vehicle-registration',
      'registration-status','person-name','person-psf','connection-status','enable-sound','sound-status','sign-in']
      .map(name=>[name,new Element()])),timers:new Map(),intervals:new Map(),documentEvents:{},windowEvents:{}};
  env.elements['regstat-screen'].className='regstat-screen idle';
  env.elements['regstat-box'].className='regstat-box';
  env.elements['regstat-config'].textContent=JSON.stringify({camera:'entry',api:'/api/regstat/entry',flash:true,sound:true,settle_ms:settleMs,...config});
  const first=deferred();let timerId=0;
  env.fetchImplementation=initialDeferred?()=>first.promise:async()=>ok(initial);
  const document={hidden:false,querySelector:selector=>env.elements[selector.slice(1)],
    addEventListener(name,callback){(env.documentEvents[name]??=[]).push(callback);}};
  const window={AudioContext:supported?audioFixture(env):undefined,
    addEventListener(name,callback){(env.windowEvents[name]??=[]).push(callback);}};
  const context={window,document,AbortController,performance:{now:()=>env.clock},
    setTimeout(callback,ms){const id=++timerId;env.timers.set(id,{callback,ms});return id;},
    clearTimeout(id){env.timers.delete(id);},
    setInterval(callback,ms){const id=++timerId;env.intervals.set(id,{callback,ms});return id;},
    clearInterval(id){env.intervals.delete(id);},
    fetch(url,options){
      assert.equal(url,'/api/regstat/entry');assert.equal(options.cache,'no-store');
      assert.equal(options.credentials,'same-origin');env.requests.push({url,options});
      return env.fetchImplementation(url,options);
    }};
  env.document=document;env.window=window;
  env.dispatch=async(name,values={})=>{
    for(const callback of env.documentEvents[name]??[])await callback({isTrusted:true,...values});await flush();
  };
  env.userGesture=async name=>{
    env.gesture=true;try{await env.dispatch(name);}finally{env.gesture=false;}
  };
  env.clickSound=async()=>{
    env.gesture=true;try{for(const callback of env.elements['enable-sound'].events.click??[])await callback();}
    finally{env.gesture=false;}await flush();
  };
  env.runPoll=async()=>{
    const timer=[...env.timers].find(([,value])=>value.ms===1000);
    assert(timer,'A new poll is scheduled only after the previous poll finishes');
    env.timers.delete(timer[0]);timer[1].callback();await flush();
  };
  env.poll=async(data,status=200)=>{
    env.fetchImplementation=async()=>status===200?ok(data):{ok:false,status};await env.runPoll();
  };
  env.completeFirst=async data=>{first.resolve(ok(data));await flush();};
  env.advance=milliseconds=>{
    env.clock+=milliseconds;const expiry=[...env.intervals.values()].find(value=>value.ms===250);
    assert(expiry,'Freshness expires independently of successful network polling');expiry.callback();
  };
  env.expire=()=>env.advance(30_001);
  env.stop=()=>{
    for(const callback of env.windowEvents.pagehide??[])callback();
    assert.equal(env.timers.size,0);assert.equal(env.intervals.size,0);
  };
  vm.runInNewContext(script,context);await flush();return env;
}
function cleared(env){
  for(const name of ['vehicle-registration','person-name','person-psf'])
    assert(['','—'].includes(env.elements[name].textContent),'Cleared private vehicle field: '+name);
  assert.equal(env.elements['regstat-box'].className,'regstat-box');
}
function idle(env){cleared(env);assert.equal(env.elements['regstat-screen'].className,'regstat-screen idle');}
function fault(env,label){
  cleared(env);assert.equal(env.elements['regstat-screen'].className,'regstat-screen fault');
  assert.equal(env.elements['registration-status'].textContent,label);
}
const cases=[],test=(name,run)=>cases.push([name,run]);

test('idle stays blank and dark while active colours can fill wide and square screens',async()=>{
  const e=await setup();idle(e);
  assert.match(css,/:root[^}]*background:\s*#000(?:[;}])/);
  assert.match(css,/\.idle[^}]*display:\s*none/,'Idle hides headings, person, plate and routine status');
  assert.match(css,/100dvh/);assert(!css.includes('aspect-ratio:1'),'A square must not constrain a wide screen');
  assert(!css.includes('80rem'),'No fixed desktop width cap on the status area');
  assert.match(css,/prefers-reduced-motion:reduce/);assert.match(css,/animation:none/);e.stop();
});
test('registered and red transitions preserve text safety and use the matching main-page tones',async()=>{
  const e=await setup({initial:response(vehicle('registered','a'.repeat(32),{name:'<img src=x onerror=alert(1)>'}))});
  assert.equal(e.elements['regstat-screen'].className,'regstat-screen vehicle');
  assert.equal(e.elements['regstat-box'].className,'regstat-box registered');
  assert.equal(e.elements['registration-status'].textContent,'Site Registered');
  assert.equal(e.elements['person-name'].textContent,'<img src=x onerror=alert(1)>');
  assert.equal(e.oscillators.length,0,'Display is immediate; audio waits for the main-page settle window');
  e.advance(settleMs);
  assert.deepEqual(trace(e),expectedTone('registered'));
  for(const [index,status,label] of [[1,'unregistered','Site Unregistered'],[2,'offboarded','Offboarded User'],[3,'blacklisted','Blacklisted']]){
    const start=e.oscillators.length;await e.poll(response(vehicle(status,String(index).repeat(32))));
    assert.equal(e.elements['regstat-screen'].className,'regstat-screen vehicle');
    assert.equal(e.elements['regstat-box'].className,'regstat-box alert flashing');
    assert.equal(e.elements['registration-status'].textContent,label);
    e.advance(settleMs);
    assert.deepEqual(trace(e,start),expectedTone(status),'Exact shared tone: '+status);
  }e.stop();
});
test('autoplay needs a gesture and an Update for one passage never repeats its tone',async()=>{
  const e=await setup({blocked:true,initial:response(vehicle('unregistered'))});
  assert.equal(e.elements['enable-sound'].hidden,false);assert.equal(e.oscillators.length,0);
  e.advance(settleMs);
  await e.clickSound();assert.equal(e.elements['enable-sound'].hidden,true);
  assert.deepEqual(trace(e),expectedTone('unregistered'));
  await e.poll(response(vehicle('unregistered','a'.repeat(32),{plate:'CORRECTED1'})));
  assert.equal(e.elements['vehicle-registration'].textContent,'CORRECTED1');
  await e.clickSound();assert.equal(e.oscillators.length,4,'Same passage plays once even after another gesture');
  await e.poll(response(vehicle('offboarded','a'.repeat(32))));
  assert.equal(e.oscillators.length,4,'A status correction for one passage is not a second alert');
  await e.poll(response(vehicle('registered','b'.repeat(32))));e.advance(settleMs);
  assert.equal(e.oscillators.length,6);
  await e.poll(response(vehicle('unregistered','a'.repeat(32))));e.advance(settleMs);
  assert.equal(e.oscillators.length,6,'Reappearing passage A after B is still a duplicate');e.stop();
});
test('pending autoplay can be unlocked by a real click, pointer or key using the same context once',async()=>{
  for(const gesture of ['click','pointerdown','keydown']){
    const e=await setup({pendingAutoplay:true,initial:response(vehicle('unregistered'))});e.advance(settleMs);
    assert.equal(e.resumeCalls,1,'The initial automatic resume is pending');
    assert.equal(e.blockedResumes.length,1);assert.equal(e.audio.state,'suspended');
    assert.equal(e.oscillators.length,0);assert.equal(e.elements['enable-sound'].hidden,false);
    if(gesture==='click')await e.clickSound();else await e.userGesture(gesture);
    assert.equal(e.audioContexts,1,'Retry reuses the same AudioContext');
    assert.equal(e.resumeCalls,2,'The gesture retries resume while the initial call is still pending');
    assert.equal(e.blockedResumes.length,0);assert.equal(e.audio.state,'running');
    assert.equal(e.elements['enable-sound'].hidden,true);
    assert.deepEqual(trace(e),expectedTone('unregistered'),'Both resume completions produce one settled tone');
    await e.clickSound();e.advance(250);
    assert.equal(e.oscillators.length,4,'Further gestures do not duplicate the passage tone');e.stop();
  }
});
test('master and Admin flags gate all three configured tone channels',async()=>{
  const configs=[
    ['registered',{...allowed,registered:false},true],['unregistered',{...allowed,unregistered:false},true],
    ['offboarded',{...allowed,unregistered:false},true],['blacklisted',{...allowed,blacklisted:false},true],
    ['registered',allowed,false],['unregistered',allowed,false],['offboarded',allowed,false]
  ];
  for(const [status,settings,hasList] of configs){
    const e=await setup({initial:response(vehicle(status),{audible_settings:settings,has_registered_list:hasList})});
    e.advance(settleMs);
    assert.equal(e.oscillators.length,0,status+' respects its Admin/list gate');e.stop();
  }
  const master=await setup({config:{sound:false},initial:response(vehicle('blacklisted'),{sound:false})});
  master.advance(settleMs);
  assert.equal(master.oscillators.length,0);assert.equal(master.elements['enable-sound'].hidden,true);master.stop();
  const blacklist=await setup({initial:response(vehicle('blacklisted'),{has_registered_list:false})});
  blacklist.advance(settleMs);
  assert.deepEqual(trace(blacklist),expectedTone('blacklisted'),'Blacklist is independent of directory availability');blacklist.stop();
});
test('settle window uses the final corrected status and never emits an early tone',async()=>{
  const e=await setup({initial:response(vehicle('registered'))});
  e.advance(settleMs-1);assert.equal(e.oscillators.length,0);
  await e.poll(response(vehicle('offboarded','a'.repeat(32),{received_ms:serverNow+100}),{server_now_ms:serverNow+100}));
  assert.equal(e.elements['registration-status'].textContent,'Offboarded User');
  e.advance(settleMs-1);assert.equal(e.oscillators.length,0,'Update restarts the settling period');
  e.advance(1);assert.deepEqual(trace(e),expectedTone('offboarded'));
  await e.poll(response(vehicle('registered')));e.advance(settleMs);
  assert.equal(e.oscillators.length,4,'One settled passage is not sounded again after another correction');e.stop();
});
test('Admin disabling a channel stops existing voices and reenable does not replay a passage',async()=>{
  const e=await setup({initial:response(vehicle('unregistered'))});e.advance(settleMs);
  assert.equal(e.oscillators.length,4);
  await e.poll(response(vehicle('unregistered'),{audible_settings:{...allowed,unregistered:false}}));
  assert(e.oscillators.every(voice=>voice.stops.length===2),'Disabling the matching channel stops its scheduled voices');
  await e.poll(response(vehicle('unregistered')));e.advance(settleMs);
  assert.equal(e.oscillators.length,4,'A settings edit does not replay the same passage');e.stop();
});
test('expiry and delayed sound permission cannot replay an old vehicle',async()=>{
  const e=await setup({blocked:true,initial:response(vehicle('unregistered'))});
  e.expire();idle(e);await e.clickSound();assert.equal(e.oscillators.length,0);
  await e.poll(response(vehicle('registered'),{server_now_ms:serverNow+30_000}));idle(e);
  await e.poll(response(vehicle('registered'),{server_now_ms:serverNow-1}));idle(e);e.stop();
});
test('flashing is optional and waiting removes the preceding red status and personal data',async()=>{
  const e=await setup({initial:response(vehicle('blacklisted'),{flash:false,sound:false})});
  assert.equal(e.elements['regstat-box'].className,'regstat-box alert');
  await e.poll(response(null,{sound:false}));idle(e);e.stop();
});
test('connection and access failures are visible neutral faults and clear private fields',async()=>{
  const e=await setup({initial:response(vehicle('registered'))});
  for(const [status,label,login] of [[401,'Sign in required',true],[403,'Sign in required',true],
      [404,'Screen unavailable',false],[409,'Screen unavailable',false],[503,'Screen unavailable',false]]){
    await e.poll(response(vehicle('registered')));await e.poll(null,status);fault(e,label);
    assert.equal(e.elements['sign-in'].hidden,!login);
  }
  await e.poll(response(vehicle('registered')));
  e.fetchImplementation=async()=>{throw Error('Synthetic network failure');};await e.runPoll();
  fault(e,'Connection lost');assert.match(e.elements['connection-status'].textContent,/Reconnecting/);e.stop();
});
test('malformed camera, vehicle or audio policy responses fail closed',async()=>{
  const malformed=[
    response(vehicle('registered'),{camera:'exit'}),response(vehicle('constructor')),
    response(vehicle('registered'),{settings_revision:'bad'}),response(vehicle('registered'),{hold_seconds:0}),
    response(vehicle('registered'),{vehicle:{status:'registered'}}),
    response(vehicle('registered'),{audible_settings:null}),
    response(vehicle('registered'),{audible_settings:{registered:true,unregistered:true}}),
    response(vehicle('registered'),{audible_settings:{...allowed,blacklisted:'yes'}}),
    response(vehicle('registered'),{has_registered_list:'yes'})
  ];
  for(const data of malformed){
    const e=await setup({initial:data});fault(e,'Connection lost');
    assert.equal(e.oscillators.length,0,'Invalid data never starts audio');e.stop();
  }
});
test('pending polling cannot overlap and hidden tabs never start a tone',async()=>{
  const e=await setup({initialDeferred:true});assert.equal(e.requests.length,1);
  await e.dispatch('visibilitychange');await e.dispatch('visibilitychange');
  assert.equal(e.requests.length,1,'Visibility changes do not duplicate an in-flight request');
  e.document.hidden=true;await e.completeFirst(response(vehicle('blacklisted')));
  assert.equal(e.oscillators.length,0,'A response received while hidden never starts sound');
  await e.runPoll();assert.equal(e.requests.length,1,'Polling waits while hidden');
  e.document.hidden=false;e.fetchImplementation=async()=>ok(response());
  await e.dispatch('visibilitychange');assert.equal(e.requests.length,2);idle(e);e.stop();
});
test('access loss during audio resume and page exit cannot release a delayed tone',async()=>{
  const e=await setup({initialDeferred:true});e.resumeWait=deferred();
  await e.completeFirst(response(vehicle('blacklisted')));e.advance(settleMs);
  await e.poll(null,401);fault(e,'Sign in required');e.resumeWait.resolve();await flush();
  assert.equal(e.oscillators.length,0,'Finishing a pending AudioContext resume cannot sound cleared private data');
  const pending=deferred();e.fetchImplementation=()=>pending.promise;await e.runPoll();
  for(const callback of e.windowEvents.pagehide??[])callback();
  assert.equal(e.requests.at(-1).options.signal.aborted,true);
  pending.resolve(ok(response(vehicle('blacklisted'),{server_now_ms:serverNow+settleMs})));await flush();
  assert.equal(e.oscillators.length,0,'A response after page exit cannot create a tone');
  assert.equal(e.timers.size,0);assert.equal(e.intervals.size,0);
});
test('unsupported audio does not prevent the status display or poll cleanup',async()=>{
  const e=await setup({supported:false,initial:response(vehicle('registered'))});
  assert.equal(e.elements['regstat-box'].className,'regstat-box registered');
  assert.equal(e.elements['enable-sound'].hidden,true);
  assert.match(e.elements['sound-status'].textContent,/unavailable/i);assert.equal(e.oscillators.length,0);e.stop();
});
(async()=>{
  for(const [name,run] of cases){await run();console.log('PASS '+name);}
  console.log('REGSTAT controls: '+cases.length+' checks passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
