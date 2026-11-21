"""Manual desktop Chromium regression with simulated mobile audio states.
Run from radio: .venv/bin/python tests/mobile_audio_browser.py
Uses isolated local ports 8124/9224 and fake research/host responses. No API use.
This verifies browser lifecycle logic, not physical iPhone/Android audio output.
"""
import asyncio,json,subprocess,tempfile
import httpx
from websockets.asyncio.client import connect

INJECT=r'''
window.testMessages=[];window.testResearch=[];
const NativeAudioContext=window.AudioContext;
window.AudioContext=class extends NativeAudioContext {
 constructor(){super();window.testContext=this;this.forcedState=null;}
 get state(){return this.forcedState || super.state;}
 resume(){this.forcedState=null;return super.resume();}
};
const nativeFetch=window.fetch;
window.fetch=async(url,...args)=>{
 if(url==='/api/research'){
  const request=JSON.parse(args[0].body); testResearch.push(request);
  testContext.forcedState='interrupted';testContext.onstatechange?.();
  const roster=request.roster.map(host=>({...host,name:{mara:'Mara',eli:'Eli',skeptic:'Kit',tester:'Riley'}[host.persona]}));
  return new Response(JSON.stringify({brief:{title:'Local fixture',uncertainties:'Test',social_context:'Test'},sources:[],roster,researched_at:new Date().toISOString(),ticket:'fake'}));
 }
 return nativeFetch(url,...args);
};
window.WebSocket=class {
 static OPEN=1;constructor(){this.readyState=1;setTimeout(()=>this.onopen?.(),0);}
 incoming(event){if(this.readyState===1)this.onmessage?.({data:JSON.stringify(event)});}
 send(raw){const m=JSON.parse(raw);testMessages.push(m);
  if(m.type==='check')setTimeout(()=>this.incoming({type:'check-ok'}),0);
  else if(m.ticket){window.showSocket=this;setTimeout(()=>this.incoming({type:'ready'}),0);}
  else if(m.type==='followup')setTimeout(()=>this.incoming({type:'followup-delivered',id:m.id,text:m.text,host:1}),0);
  else if(m.type==='stop')setTimeout(()=>this.incoming({type:'relay-closed',finalized:true,reason:'stop'}),0);
 }
 close(){this.readyState=3;this.onclose?.({code:1000});}
};
'''
async def main():
 with tempfile.TemporaryDirectory(prefix='radio-mobile-') as profile:
  server=subprocess.Popen(['.venv/bin/uvicorn','tests.browser_fixture:fixture','--port','8124'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
  browser=subprocess.Popen(['chromium','--headless','--no-sandbox','--remote-debugging-port=9224',f'--user-data-dir={profile}','about:blank'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
  try:
   async with httpx.AsyncClient(trust_env=False) as client:
    for _ in range(400):
     try:
      tabs=(await client.get('http://127.0.0.1:9224/json')).json();await client.get('http://127.0.0.1:8124');break
     except Exception:await asyncio.sleep(.1)
   async with connect(tabs[0]['webSocketDebuggerUrl']) as ws:
    seq=0
    async def call(method,params={}):
     nonlocal seq
     seq+=1;await ws.send(json.dumps({'id':seq,'method':method,'params':params}))
     while True:
      data=json.loads(await ws.recv())
      if data.get('id')==seq:
       assert 'error' not in data,data
       return data.get('result',{})
    async def js(expr):
     r=await call('Runtime.evaluate',{'expression':expr,'awaitPromise':True,'returnByValue':True,'userGesture':True});assert 'exceptionDetails' not in r,r
     return r['result'].get('value')
    async def until(expr):
     for _ in range(400):
      if await js(expr):return
      await asyncio.sleep(.05)
     raise AssertionError((expr,await js("document.body.innerText")))
    await call('Page.enable')
    await call('Emulation.setDeviceMetricsOverride',{'width':390,'height':844,'deviceScaleFactor':2,'mobile':True})
    await call('Page.addScriptToEvaluateOnNewDocument',{'source':INJECT})
    await call('Page.navigate',{'url':'http://127.0.0.1:8124/'})
    await until("!document.getElementById('host-studio').disabled && !document.getElementById('studio').hidden")
    assert await js("document.documentElement.scrollWidth <= innerWidth && innerWidth===390")
    assert await js("document.getElementById('persona-0').options.length===6 && document.getElementById('voice-0').options.length===6 && document.getElementById('persona-0').value==='mara'")
    await js("""for(const [id,value] of Object.entries({'persona-0':'skeptic','voice-0':'vesper','persona-1':'tester','voice-1':'quartz'})){
      const select=document.getElementById(id);select.value=value;select.dispatchEvent(new Event('change',{bubbles:true}));
    }""")
    assert await js("document.querySelector('#host-0 .host-name').textContent==='Kit'")
    await call('Page.reload')
    await until("!document.getElementById('host-studio').disabled && document.getElementById('persona-0').value==='skeptic'")
    assert await js("document.getElementById('voice-1').value==='quartz'")
    assert await js("testResearch.length===0")
    print('PASS: 390px roster, six voices, independent controls and reload without research')
    await js("document.getElementById('test-sound').click()")
    await until("document.getElementById('audio-status').textContent.includes('Playing a short tone')")
    await until("!document.getElementById('test-sound').disabled && window.testContext?.state==='closed'")
    assert await js("document.getElementById('audio-status').textContent === ''")
    print('PASS: free tone runs and closes its AudioContext')
    await js("document.getElementById('question').value='Test mobile recovery';document.getElementById('start').click()")
    await until("!document.getElementById('enable-audio').hidden")
    assert await js("testMessages.filter(x=>x.ticket).length===0")
    print('PASS: interruption during research prevents opening host sessions')
    await js("document.getElementById('enable-audio').click()")
    await until("testMessages.some(x=>x.type==='go')")
    assert await js("testResearch.length===1 && testResearch[0].roster[0].persona==='skeptic' && testResearch[0].roster[1].voice==='quartz' && document.getElementById('host-studio').disabled")
    await js("document.getElementById('followup').value='Does that always work?';document.getElementById('send').click()")
    await until("document.getElementById('followup-status').textContent.includes('Riley')")
    await js("showSocket.incoming({type:'relay-closed',finalized:true,reason:'segment_complete',next_host:1})")
    await until("testMessages.filter(x=>x.ticket).length===2")
    assert await js("testMessages.filter(x=>x.ticket).every(x=>x.ticket==='fake') && testMessages.filter(x=>x.ticket)[1].history.includes('Does that always work?') && testResearch.length===1")
    print('PASS: fresh gesture, stable cast + follow-up through rollover, one research call')
    await js("testContext.forcedState='interrupted';testContext.onstatechange()")
    await until("!document.getElementById('start').disabled")
    assert await js("testMessages.some(x=>x.type==='stop') && testContext.state==='interrupted'")
    # Forced state hides the native closed state; verify native close directly.
    assert await js("(testContext.forcedState=null,window.testContext?.state==='closed')")
    print('PASS: live interruption sends stop and closes audio')
    await js("document.getElementById('start').click()")
    await until("!document.getElementById('enable-audio').hidden")
    before=await js("testMessages.filter(x=>x.ticket).length")
    await js("document.getElementById('stop').click()")
    await until("!document.getElementById('start').disabled")
    assert await js("testMessages.filter(x=>x.ticket).length")==before
    print('PASS: stopping while awaiting audio opens no host sessions')
    await js("document.getElementById('reset-hosts').click()")
    assert await js("document.getElementById('persona-0').value==='mara' && document.getElementById('voice-1').value==='vesper'")
    print('PASS: original Mara and Eli preset restores both personality and voice')
  finally:
   browser.terminate();server.terminate();browser.wait();server.wait()
asyncio.run(main())
