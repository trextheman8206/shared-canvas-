const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const file = process.argv[2];
let source = fs.readFileSync(file, 'utf8').replace(/^import .*$/mg, '').replace(/\bexport /g, '');
let state = {connected:false,liveText:'',liveThinking:'',log:[],messages:[],toolEpoch:0,chats:{active:'a'},prefs:{}};
let socket;
class Socket {
  static OPEN=1;
  constructor(){this.readyState=0;this.sent=[];socket=this;}
  send(text){this.sent.push(JSON.parse(text));}
}
const context=vm.createContext({WebSocket:Socket,EventTarget,CustomEvent,Event,setTimeout,clearTimeout,
  location:{protocol:'http:',host:'test.invalid'},crypto:require('crypto').webcrypto,
  window:{dispatchEvent(){},location:{replace(){}}},fetch:async()=>({json:async()=>({signed_in:true})}),
  useStore:{getState:()=>state,setState:(update)=>{state={...state,...(typeof update==='function'?update(state):update)}}},
  applyPatch:(s,p)=>({...s,...p})});
vm.runInContext(source,context);
async function run(){
  vm.runInContext('connect()',context);
  assert.equal(vm.runInContext("send({type:'focus'})",context),false,'disconnected send must report failure');
  assert.equal(typeof context.sendChat,'function','chat needs acknowledgement');
  await assert.rejects(context.sendChat({type:'chat',text:'keep this draft'}),/connect/i);
  socket.readyState=1; socket.onopen();
  let settled=false;
  const sent=context.sendChat({type:'chat',text:'one',message_id:'fixed-message-id'}).then(()=>{settled=true});
  await Promise.resolve();
  assert.equal(settled,false,'sending bytes is not acceptance');
  assert.equal(socket.sent.at(-1).message_id,'fixed-message-id');
  socket.onmessage({data:JSON.stringify({type:'chat_ack',message_id:'fixed-message-id',ok:true})});
  await sent;
  assert.equal(settled,true);
  state.liveText='stale partial'; state.liveThinking='stale thinking';
  socket.onmessage({data:JSON.stringify({type:'hello',client_id:'new',history:[],agent:{status:'idle'},computer:{mode:'off'},snapshot:{state:{},manifest:{},version:1,locks:[]}})});
  assert.equal(state.liveText,''); assert.equal(state.liveThinking,'');
  console.log('transport: disconnected drafts, acknowledgement and reconnect reconciliation passed');
}
run().catch(error=>{console.error(error);process.exitCode=1});
