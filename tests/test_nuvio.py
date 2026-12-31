"""Exercise range playback and confinement on the actual host HTTP handler."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

APP = Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0,str(APP))
spec = importlib.util.spec_from_file_location('nuvio_build', APP/'build.py')
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)
# serve's sibling import is isolated to this module load.
spec = importlib.util.spec_from_file_location('nuvio_serve', APP/'serve.py')
serve = importlib.util.module_from_spec(spec)
old = sys.modules.get('build')
sys.modules['build'] = build
try:
    spec.loader.exec_module(serve)
finally:
    if old is None:
        del sys.modules['build']
    else:
        sys.modules['build'] = old


class NuvioHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)/'ui'
        root.mkdir()
        (root/'index.html').write_bytes(b'NUVIO fixture')
        outside = Path(self.tmp.name)/'outside.txt'
        outside.write_bytes(b'not served')
        (root/'escape.txt').symlink_to(outside)
        self.clip = Path(self.tmp.name)/'clip.mp4'
        self.clip.write_bytes(bytes(range(256)))
        self.server = serve.server(root, self.clip, '127.0.0.1', 0, 'http://fixture.invalid')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:'+str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def get(self, path, value=None, method='GET'):
        headers = {'Range': value} if value else {}
        return urllib.request.urlopen(urllib.request.Request(self.url+path, headers=headers, method=method), timeout=2)

    def test_seek_ranges_and_head(self):
        for value, expected in [('bytes=10-19',bytes(range(10,20))),('bytes=250-',bytes(range(250,256))),('bytes=-3',bytes(range(253,256)))]:
            with self.get('/ps5-test/clip.mp4', value) as response:
                self.assertEqual(response.status, 206)
                self.assertEqual(response.read(), expected)
        with self.get('/ps5-test/clip.mp4','bytes=10-19','HEAD') as response:
            self.assertEqual(response.headers['Content-Length'],'10')
            self.assertEqual(response.read(),b'')

    def test_invalid_ranges_and_confinement(self):
        for value in ('bytes=256-', 'bytes=20-10', 'bytes=-0', 'bytes=1-2,4-5', 'bytes=-'):
            with self.assertRaises(urllib.error.HTTPError) as exc:
                self.get('/ps5-test/clip.mp4',value)
            self.assertEqual(exc.exception.code,416)
        for path in ('/%2e%2e/outside.txt','/escape.txt'):
            with self.assertRaises(urllib.error.HTTPError) as exc:
                self.get(path)
            self.assertEqual(exc.exception.code,403)

    def test_catalog_and_stream_contract(self):
        import json
        with self.get('/ps5-test/catalog/movie/ps5-test.json') as response:
            item = json.load(response)['metas'][0]
        with self.get('/ps5-test/stream/movie/'+item['id']+'.json') as response:
            self.assertEqual(json.load(response)['streams'][0]['url'], 'http://fixture.invalid/ps5-test/clip.mp4')
            self.assertEqual(response.headers['Access-Control-Allow-Origin'],'*')
        with self.get('/') as response:
            self.assertEqual(response.read(),b'NUVIO fixture')


class PS5InputTests(unittest.TestCase):
    def test_triangle_opens_search_input_without_bypassing_dialogs_or_profiles(self):
        import shutil
        import subprocess
        node = shutil.which('node')
        if not node:self.skipTest('Node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
let route='home',modal=false,overlay=false,selected=null,navigations=0,release,inGesture=false;
const input={id:'searchInput',isConnected:true,getAttribute:()=>null,getClientRects:()=>[{}],
 matches:()=>true,contains:()=>false,
 focus(){assert.equal(inGesture,true,'Input focus must not wait for navigation');selected=this;}};
const screen={container:{querySelector:s=>s==='#searchInput'?input:
 s.includes('overlay')?(overlay?{}:null):selected},focusNode:(old,node)=>{selected=node;}};
const events={};
const Router={getCurrent:()=>route,getCurrentScreen:()=>screen,
 async navigate(next){navigations++;route=next;await new Promise(resolve=>release=resolve);}};
const context={Router,__NUVIO_PS5__:true,window:{addEventListener:(type,fn)=>events[type]=fn},
 initPs5SearchKeyboard(){},requestPs5SearchKeyboard(){},
 document:{hidden:false,body:{classList:{contains:()=>modal}}},console};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1],'utf8').replace(/^import .*$/mg,'')
 .replace('export function','function')+'\ninitPs5Navigation();',context);
const settle=()=>new Promise(setImmediate);
(async()=>{
 for(const blocked of ['profileSelection','authQrSignIn','experienceModeSelection','player']) {
  route=blocked;events['nuvio:controller-menu']();await settle();assert.equal(navigations,0);
 }
 route='detail';modal=true;events['nuvio:controller-menu']();await settle();
 modal=false;overlay=true;events['nuvio:controller-menu']();await settle();
 assert.equal(navigations,0);overlay=false;
 inGesture=true;
 events.keydown({key:'F1',keyCode:112,preventDefault(){},stopImmediatePropagation(){}});
 inGesture=false;
 assert.equal(route,'search');assert.equal(selected,input);assert.equal(navigations,1);
 events['nuvio:controller-menu'](); // A duplicate while navigation completes is ignored.
 release();await settle();assert.equal(navigations,1);
 // Already on Search: refocus synchronously without remounting or clearing text.
 input.value='asymmetric query';selected=null;inGesture=true;
 events['nuvio:controller-menu']();inGesture=false;await settle();
 assert.equal(navigations,1);assert.equal(input.value,'asymmetric query');assert.equal(selected,input);
 selected=null;
 events.keydown({key:'F1',keyCode:112,repeat:true,preventDefault(){},stopImmediatePropagation(){}});
 await settle();assert.equal(selected,null);
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
        subprocess.run([node,'-e',script,str(APP/'ps5-navigation.js')],check=True,timeout=10)

    def test_x_activates_screen_or_modal_focus_once(self):
        import shutil
        import subprocess
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable; HTTP tests still run without it')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
let listener,focused=null,overlay=null,modal=false,dialog=null,stopped=0;
const body={classList:{contains:()=>modal},dispatchEvent(){}};
const screen={container:{classList:{contains:()=>false},querySelector:s=>s.includes('overlay')?overlay:focused}};
const listeners={};
const document={body,addEventListener:(name,fn)=>{listeners[name]=fn;listener=fn;},querySelectorAll:()=>dialog?[dialog]:[]};
const windowEvents={};let controllerDialogs=0;
const context={window:{addEventListener:(name,fn)=>{windowEvents[name]=fn;}},document,__NUVIO_PS5__:true,
  NuvioDialog:class{constructor(o){this.o=o;} mount(){controllerDialogs++;return this;} destroy(){}},
  initPs5SearchKeyboard(){},requestPs5SearchKeyboard(){},
  Router:{getCurrentScreen:()=>screen},KeyboardEvent:class{constructor(type,init){Object.assign(this,init);this.type=type;this.keyCode=0;this.which=0;}}};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);
vm.runInContext(fs.readFileSync(process.argv[2],'utf8').replace(/^import .*$/mg,'').replace('export function','function')+'\ninitPs5Navigation();',context);
const e=(target={})=>({button:0,target,preventDefault(){stopped++;},stopImmediatePropagation(){stopped++;}});
function node(text=false){return {events:[],clicks:0,isConnected:true,disabled:false,dataset:{},closest:()=>null,
  getAttribute:()=>null,getClientRects:()=>[{}],matches:()=>text,focus(){this.domFocused=true;},
  contains(target){return target===this;},
  click(){this.clicks++;listener(e(this));},dispatchEvent(e){assert.equal(e.keyCode,13);assert.equal(e.which,13);this.events.push(e.type);}};}
listener(e()); assert.equal(stopped,2); // No focus never activates the stationary pointer.
focused=node();listener(e());assert.deepEqual(focused.events,['keydown','keyup']);
const stoppedBeforeProgrammatic=stopped;
listener({...e(focused),isTrusted:false}); // Upstream Enter -> .click() reaches its own action listener.
assert.equal(stopped,stoppedBeforeProgrammatic);assert.equal(focused.events.length,2);
let pointerPrevented=false;context.window.__nuvioPs5PointerDown({button:0,target:{},preventDefault(){pointerPrevented=true;}});
assert.equal(pointerPrevented,true);
listener(e(focused));assert.equal(focused.events.length,4); // Pointer on focus also activates once.
listener({...e(),button:2});assert.equal(focused.events.length,4);
modal=true;const button=node();dialog={classList:{contains:()=>false},querySelector:()=>button};
listener(e());assert.deepEqual(button.events,['keydown','keyup']);assert.equal(focused.events.length,4);
dialog.querySelector=()=>null;listener(e());assert.equal(focused.events.length,4); // Modal mounting.
dialog.classList.contains=()=>true;listener(e());assert.equal(focused.events.length,4); // Modal exiting.
modal=false;const field=node(true);overlay={querySelector:()=>field};listener(e());
assert.equal(field.domFocused,true);assert.equal(field.clicks,1);assert.equal(focused.events.length,4);
field.disabled=true;listener(e());assert.equal(field.clicks,1); // Disabled overlay cannot fall through.
overlay=null;focused.isConnected=false;listener(e());assert.equal(focused.events.length,4);
// Cards moving beneath a stationary pointer must not replace controller focus.
const selected=node(),underPointer=node();focused=selected;
for(const type of ['mouseover','mouseenter','mousemove','mouseout','mouseleave',
                   'pointerover','pointerenter','pointermove','pointerout','pointerleave']) {
  let blocked=false;
  listeners[type]?.({target:underPointer,stopImmediatePropagation(){blocked=true;}});
  if(!blocked) focused=underPointer; // Screen hover handler would select this card.
  listeners.click(e());
  assert.equal(focused,selected,`${type} replaced controller focus`);
}
assert.equal(selected.events.length,20);assert.equal(underPointer.events.length,0);
// Observed Square events open item actions; Options (F3) always opens Controller menu even on Home cards.
(async()=>{
  let itemMenus=0;
  for(const target of ['continueWatching','episode','playDefault']) {
    focused=node();focused.dataset.action=target;
    screen.isHomeHoldTarget=n=>n.dataset.action==='continueWatching';
    screen.isEpisodeHoldTarget=n=>n.dataset.action==='episode';
    const showMenu=()=>{itemMenus++;modal=true;dialog={classList:{contains:()=>false},querySelector:()=>button};};
    screen.openHoldMenuForNode=screen.openEpisodeHoldMenu=screen.openHeroPlayMenu=showMenu;
    for(const event of [{key:'F2',keyCode:113},{key:'',keyCode:113}]) {
      const keyEvent={...e(),...event};
      windowEvents.keydown?.({...keyEvent,repeat:true});assert.equal(modal,false);
      windowEvents.keydown?.(keyEvent);
      assert.equal(modal,true,`${target} must offer item actions on Square (${event.key || event.keyCode})`);
      assert.deepEqual(focused.events,[]); // No background playback activation.
      const previous=button.events.length;listener(e());
      assert.equal(button.events.length,previous+2); // X operates the menu.
      await new Promise(setImmediate);
      modal=false;
    }
  }
  focused=node();focused.dataset.action='continueWatching';
  screen.isHomeHoldTarget=()=>true;
  const beforeItems=itemMenus;
  windowEvents.keydown?.({...e(),key:'F3',keyCode:114});
  assert.equal(itemMenus,beforeItems,'Options/Menu must not open home item actions');
  assert.equal(controllerDialogs,1,'Options/Menu must open Controller menu');
  focused=node(true);windowEvents.keydown?.({...e(),key:'F2',keyCode:113});
  assert.equal(modal,false); // Do not interrupt text entry with a page menu.
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
        subprocess.run([node, '-e', script, str(APP/'ps5-input.js'), str(APP/'ps5-navigation.js')], check=True, timeout=10)

    def test_native_button_poll_does_not_replay_stale_presses(self):
        import shutil
        import subprocess
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
let request,timer,modal=false,focused=true;const events=[],keys=[];
function target(name){return {isConnected:true,getAttribute:()=>null,getClientRects:()=>[1],
 dispatchEvent:e=>keys.push([name,e.type,e.key,e.keyCode,e.which])};}
const page=target('page'),dialog=target('dialog');
const document={hidden:false,body:{classList:{contains:()=>modal}},
 addEventListener(){},
 querySelectorAll:()=>[{classList:{contains:()=>false},querySelector:()=>focused?dialog:null}]};
const context={__NUVIO_PS5__:true,document,Event:class{constructor(type){this.type=type;}},
 CustomEvent:class{constructor(type,init){this.type=type;this.detail=init.detail;}},
 KeyboardEvent:class{constructor(type,init){this.type=type;this.key=init.key;this.keyCode=0;this.which=0;}},
 Router:{getCurrentScreen:()=>({container:{querySelector:s=>s==='.focused'&&focused?page:null}})},
  initPs5SearchKeyboard(){},requestPs5SearchKeyboard(){},
  window:{__evoHook:true,addEventListener(){},dispatchEvent:e=>events.push(e.detail?e.type+':'+e.detail:e.type)},
  setTimeout:fn=>{timer=fn;},XMLHttpRequest:class{constructor(){request=this;}open(){}send(){}}};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1],'utf8').replace(/^import .*$/mg,'').replace('export function','function')+'\ninitPs5Navigation();',context);
function response(options,menu,status=200,navigation=0,direction=0,keyboard=0,shortcut=0){request.status=status;request.responseText=JSON.stringify({options,menu,navigation,direction,keyboard,shortcut});request.onload();request.onloadend();timer();}
response(7,2);assert.deepEqual(events,[]); // Establish a baseline, not seven old presses.
response(8,2);assert.deepEqual(events,['nuvio:options']);
response(8,2);assert.equal(events.length,1); // A held native button does not replay.
response(8,3);assert.deepEqual(events,['nuvio:options','nuvio:controller-menu']);
response(9,3,503);response(10,3);assert.equal(events.length,2); // Reconnect discards old edges.
document.hidden=true;response(11,3);document.hidden=false;timer();response(12,3);
assert.equal(events.length,2); // Backgrounding and a late response cannot queue a menu.
response(13,3);assert.equal(events.length,3);
for(const [sequence,direction,key,code] of [[1,2,'ArrowRight',39],[2,1,'ArrowUp',38],
 [3,4,'ArrowLeft',37],[4,3,'ArrowDown',40]]) {
 response(13,3,200,sequence,direction);
 assert.deepEqual(keys.slice(-2),[['page','keydown',key,code,code],['page','keyup',key,code,code]]);
}
assert.equal(keys.length,8);
response(13,3,200,4,3);assert.equal(keys.length,8); // No replay on unchanged counter.
response(13,3,200,20,2);assert.equal(keys.length,10); // Coalesce delayed repeats, not a burst.
modal=true;response(13,3,200,21,4);
assert.deepEqual(keys.slice(-2),[['dialog','keydown','ArrowLeft',37,37],['dialog','keyup','ArrowLeft',37,37]]);
focused=false;response(13,3,200,22,1);assert.equal(keys.length,12); // Never navigate the page behind an unready dialog.
focused=true;response(13,3,200,23,9);assert.equal(keys.length,12); // Invalid direction ignored.
response(13,3,503,24,1);response(13,3,200,25,1);assert.equal(keys.length,12);
document.hidden=true;response(13,3,200,26,1);document.hidden=false;timer();
response(13,3,200,27,1);assert.equal(keys.length,12); // Baseline after resume, no queued navigation.
response(13,3,200,28,3);assert.equal(keys.length,14);
response(13,3,200,28,3,1,1);assert.equal(events.at(-1),'nuvio:keyboard-shortcut:shift');
const count=events.length;response(13,3,200,28,3,1,1);assert.equal(events.length,count);
response(13,3,200,28,3,2,2);assert.equal(events.at(-1),'nuvio:keyboard-shortcut:submit');
modal=false;response(13,3,200,28,3,3,1);assert.equal(events.length,count+1);
modal=true;response(13,3,200,28,3,3,1);assert.equal(events.length,count+1); // No replay when opening a keyboard.
response(13,3,200,28,3,4,9);assert.equal(events.length,count+1); // No guessed shortcut.
response(13,3,503,28,3,5,1);response(13,3,200,28,3,6,1);assert.equal(events.length,count+1);
response(13,3,200,28,3,7,2);assert.equal(events.length,count+2);
response(13,3,200,28,3,8,3);assert.equal(events.at(-1),'nuvio:keyboard-shortcut:left');
response(13,3,200,28,3,9,4);assert.equal(events.at(-1),'nuvio:keyboard-shortcut:right');
response(13,3,200,28,3,9,4);assert.equal(events.length,count+4); // Held R1 does not replay.
"""
        subprocess.run([node, '-e', script, str(APP/'ps5-navigation.js')], check=True, timeout=10)

    def test_native_stick_synthesis_and_controller_shortcuts(self):
        import polish
        import shutil
        import subprocess
        import tempfile
        compiler = shutil.which('cc')
        if not compiler:
            self.skipTest('No host C compiler')
        sample_c = (
            '/* Nuvio\'s hold-able buttons\n */\n"var nvTitle=\'\';function nvNoteTitle()"\n'
            '"if(NUVIO){document.addEventListener(\'click\',function(e){nvNoteTitle();"'
            '" k(\'keydown\');setTimeout(function(){k(\'keyup\');},60);},true);}"\n'
            'static char s_hook_profile[16];\n'
            'static void serve_evo(int fd, const char *path) {\n'
            '    if (0) {\n'
            '    } else if (!strncmp(path, "/evo/close", 10)) {\n'
            '    }\n'
            '}\n'
        )
        emitted = polish.patch_controller_hook(sample_c)
        test_c = r'''
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
static pthread_mutex_t s_mx = PTHREAD_MUTEX_INITIALIZER;
static char last_body[256];
static void respond(int fd, const char *status, const char *type, const char *body, size_t n) {
    (void)fd; (void)type;
    assert(!strcmp(status, "200 OK"));
    assert(n < sizeof last_body);
    memcpy(last_body, body, n);
    last_body[n] = 0;
}
static void tlog(const char *fmt, ...) { (void)fmt; }
static int g_remote_glyphs = 0;
int nuvio_remote_menu_seen(void) { return 0; }
int nuvio_remote_glyphs(void) { return g_remote_glyphs; }
static void evo_webui_controller(int options, int menu, int direction, int shortcut);
''' + emitted.split('static char s_hook_profile[16];', 1)[1] + r'''
int main(void) {
    evo_webui_controller(0, 0, 2, 5);
    serve_evo(0, "/evo/controller");
    assert(strstr(last_body, "\"navigation\":1,\"direction\":2,\"keyboard\":1,\"shortcut\":5"));
    assert(strstr(last_body, "\"remote\":0"));
    g_remote_glyphs = 1;
    evo_webui_controller(0, 0, 0, 8);
    serve_evo(0, "/evo/controller");
    assert(strstr(last_body, "\"keyboard\":2,\"shortcut\":8,\"remote\":1"));
    evo_webui_controller(0, 0, 0, 6);
    serve_evo(0, "/evo/controller");
    assert(strstr(last_body, "\"navigation\":1,\"direction\":2,\"keyboard\":3,\"shortcut\":6"));
    evo_webui_controller(0, 0, 0, 7);
    serve_evo(0, "/evo/controller");
    assert(strstr(last_body, "\"navigation\":1,\"direction\":2,\"keyboard\":4,\"shortcut\":7"));
    evo_webui_controller(0, 0, 9, 9);
    serve_evo(0, "/evo/controller");
    assert(strstr(last_body, "\"navigation\":1,\"direction\":2,\"keyboard\":4,\"shortcut\":7"));
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)/'probe.c'
            exe = Path(tmp)/'probe'
            src.write_text(test_c)
            subprocess.run([compiler, '-Wall', '-Wextra', '-Werror', str(src), '-lpthread', '-o', str(exe)], check=True, timeout=20)
            subprocess.run([str(exe)], check=True, timeout=10)
        osd_inc = (APP/'ps5-player-skin-osd.inc').read_text()
        self.assertIn('ui::Button::touchpad, "Sub delay"', osd_inc)
        polish_src = (APP/'polish.py').read_text()
        self.assertIn('Pressed & PadButtons::TouchPad ? 6'.replace('Pressed', 'pressed'), polish_src)
        self.assertIn('PadButtons::L2 ? 5', polish_src)
        self.assertIn('const float kNativeStickThreshold = 0.48f;', polish_src)

    def test_browse_sticks_and_shoulder_shortcuts(self):
        import shutil
        import subprocess
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
let request,timer,modal=false,hasFocus=false,currentRoute='detail',nowMs=1000,nowSpy;
const events=[],keys=[],clicks=[],devices=[],dialogs=[],windowListeners={},docListeners={};
let holdActionHandled=false;
function makeControl(attrs={}){
  const classes=new Set(attrs.classes||[]);
  return {isConnected:true,disabled:false,dataset:attrs.dataset||{},
    classList:{contains:c=>classes.has(c),add:c=>classes.add(c),remove:c=>classes.delete(c)},
    matches:s=>s.split(',').some(p=>classes.has(p.trim().replace(/^\./,''))),
    getAttribute:()=>null,getClientRects:()=>[1],focus(){this.focused=true;},
    click(){clicks.push(attrs.name);attrs.onClick?.();},
    dispatchEvent:e=>keys.push([attrs.name,e.type,e.key,e.keyCode])};
}
const s1=makeControl({name:'season1',classes:['series-season-btn','focusable','focused'],onClick(){s2.classList.remove('focused');s1.classList.add('focused');}});
const s2=makeControl({name:'season2',classes:['series-season-btn','focusable'],onClick(){s1.classList.remove('focused');s2.classList.add('focused');}});
const playBtn=makeControl({name:'playDefault',classes:['focusable']});
const refreshBtn=makeControl({name:'refreshStreams',classes:['focusable']});
const sidebarBtn=makeControl({name:'toggleSidebar',classes:['focusable']});
const screenContainer={isConnected:true,disabled:false,scrollTop:0,
  scrollTo({top}){this.scrollTop=top;},
  getAttribute:()=>null,getClientRects:()=>[1],
  dispatchEvent:e=>keys.push(['container',e.type,e.key,e.keyCode]),
  querySelector(s){
    if(s==='[data-overlay-root], .settings-dialog-backdrop') return null;
    if(s==='.focused') return hasFocus?s1:null;
    if(s==='[data-action="playDefault"]') return currentRoute==='detail'?playBtn:null;
    if(s.includes('[data-action="refreshStreams"]')) return currentRoute==='stream'?refreshBtn:null;
    if(s.includes('[data-action="toggleSidebar"]')) return currentRoute==='home'?sidebarBtn:null;
    return null;
  },
  querySelectorAll(s){return s.includes('series-season-btn')?[s1,s2]:[];}};
const document={hidden:false,activeElement:null,
  body:{classList:{contains:()=>modal},dispatchEvent:e=>keys.push(['body',e.type,e.key,e.keyCode])},
  addEventListener:(n,fn)=>{docListeners[n]=fn;},querySelector:()=>null,querySelectorAll:()=>[]};
const RealDate=Date;
class FakeDate extends RealDate{static now(){return nowMs;}}
let currentDevice='controller';
const context={__NUVIO_PS5__:true,Date:FakeDate,performance:{now:()=>nowMs},document,
  Event:class{constructor(type){this.type=type;}},
  CustomEvent:class{constructor(type,init){this.type=type;this.detail=init.detail;}},
  KeyboardEvent:class{constructor(type,init){Object.assign(this,init);this.type=type;this.keyCode=0;this.which=0;}},
  NuvioDialog:class{constructor(opts){this.opts=opts;}mount(){dialogs.push([this.opts.title,this.opts.subtitle]);return this;}destroy(){}},
  Router:{getCurrent:()=>currentRoute,getCurrentScreen:()=>({container:screenContainer,
    isHomeHoldTarget:()=>holdActionHandled,
    openHoldMenuForNode:()=>clicks.push('itemActions')})},
  initPs5SearchKeyboard(){},requestPs5SearchKeyboard(){},
  inputDevice:()=>currentDevice,noteRemoteMenu(){},
  window:{__evoHook:true,
          __nuvioNoteInput:(d)=>{currentDevice=d;devices.push(d);},
          addEventListener:(n,fn)=>{windowListeners[n]=fn;},
          dispatchEvent:e=>events.push(e.detail?e.type+':'+e.detail:e.type)},
  setTimeout:fn=>{timer=fn;},XMLHttpRequest:class{constructor(){request=this;}open(){}send(){}}};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1],'utf8').replace(/^import .*$/mg,'').replace('export function','function')+'\ninitPs5Navigation();',context);
function poll(overrides={}){
  const payload=Object.assign({options:1,menu:1,navigation:1,direction:0,keyboard:1,shortcut:0},overrides);
  request.status=200;request.responseText=JSON.stringify(payload);request.onload();request.onloadend();timer();
}
poll(); // baseline
// Simultaneous menu + options + focusless stick movement works in a single frame.
poll({options:2,menu:2,navigation:2,direction:3});
assert.deepEqual(events,['nuvio:controller-menu','nuvio:options']);
assert.deepEqual(keys.slice(-2),[['container','keydown','ArrowDown',40],['container','keyup','ArrowDown',40]]);
// Unready modal never falls through to container or page behind modal.
modal=true;keys.length=0;poll({options:2,menu:2,navigation:3,direction:1});
assert.equal(keys.length,0);
modal=false;hasFocus=true;
// Non-modal controller shortcuts: R1=4/L1=3 switch seasons, R2=2 plays default, L2=5 scrolls top, TouchPad=6 toggles home sidebar (not duplicate stream refresh).
poll({options:2,menu:2,navigation:3,keyboard:2,shortcut:4});
assert.deepEqual(clicks,['season2']);
nowMs+=250;poll({options:2,menu:2,navigation:3,keyboard:3,shortcut:3});
assert.deepEqual(clicks,['season2','season1']);
nowMs+=250;poll({options:2,menu:2,navigation:3,keyboard:4,shortcut:2});
assert.deepEqual(clicks,['season2','season1','playDefault']);
screenContainer.scrollTop=300;nowMs+=250;poll({options:2,menu:2,navigation:3,keyboard:5,shortcut:5});
assert.equal(screenContainer.scrollTop,0);
currentRoute='stream';nowMs+=250;poll({options:2,menu:2,navigation:3,keyboard:6,shortcut:6});
assert.equal(clicks.length,3); // Stream relies on Square for Refresh, not duplicate TouchPad.
currentRoute='home';nowMs+=250;poll({options:2,menu:2,navigation:3,keyboard:7,shortcut:6});
assert.equal(clicks.at(-1),'toggleSidebar');
// Keyboard F6 also steps tabs; duplicate within 180ms deduplicates.
currentRoute='detail';nowMs+=250;
windowListeners.keydown({key:'F6',keyCode:117,preventDefault(){},stopImmediatePropagation(){}});
assert.equal(clicks.at(-1),'season2');
windowListeners.keydown({key:'F6',keyCode:117,preventDefault(){},stopImmediatePropagation(){}});
assert.equal(clicks.length,5);
// Native /evo/controller remote flag switches web UI device on edges without clobbering browser detection.
devices.length=0;
nowMs+=250;poll({options:2,menu:2,navigation:3,keyboard:7,shortcut:6,remote:1});
assert.equal(devices.at(-1),'remote');
nowMs+=250;poll({options:2,menu:2,navigation:3,keyboard:7,shortcut:6,remote:0});
assert.equal(devices.at(-1),'controller');
currentDevice='remote';devices.length=0;
nowMs+=250;poll({options:2,menu:2,navigation:3,keyboard:7,shortcut:6,remote:0});
assert.equal(devices.length,0);
// Shortcut 7 (Square / Display) refreshes streams once even when browser F2 arrives alongside native poll.
currentRoute='stream';nowMs+=250;poll({options:2,menu:2,navigation:3,keyboard:8,shortcut:7,remote:1});
assert.equal(clicks.at(-1),'refreshStreams');
const clicksBeforeDup=clicks.length;
windowListeners.keydown({key:'F2',keyCode:113,preventDefault(){},stopImmediatePropagation(){}});
assert.equal(clicks.length,clicksBeforeDup);
// Shortcut 8 (Hold OK) opens item actions, suppresses only the single release click, and falls back to controller menu.
currentRoute='home';holdActionHandled=true;nowMs+=250;poll({options:2,menu:2,navigation:3,keyboard:9,shortcut:8,remote:1});
assert.equal(clicks.at(-1),'itemActions');
let stopped=false;
context.window.__nuvioPs5Activate({isTrusted:true,button:0,preventDefault(){stopped=true;},stopImmediatePropagation(){}});
assert.equal(stopped,true);
// Subsequent click immediately after the suppressed release click is NOT swallowed.
let secondStopped=false;
keys.length=0;
context.window.__nuvioPs5Activate({isTrusted:true,button:0,preventDefault(){secondStopped=true;},stopImmediatePropagation(){}});
assert.equal(secondStopped,true); // Redirects to focused node Enter rather than dropping.
assert.ok(keys.some(k=>k[2]==='Enter'));
(async()=>{
  await new Promise(r=>setImmediate(r));
  holdActionHandled=false;dialogs.length=0;nowMs+=1000;
  poll({options:2,menu:2,navigation:3,keyboard:10,shortcut:8,remote:1});
  await new Promise(r=>setImmediate(r));
  assert.equal(dialogs.at(-1)[0],'Controller menu');
  assert.ok(dialogs.at(-1)[1].includes('Hold OK'));
  // WebTV ChannelUp/ChannelDown switches seasons when delivered via browser keydown.
  currentRoute='detail';nowMs+=250;
  windowListeners.keydown({key:'ChannelDown',keyCode:428,preventDefault(){},stopImmediatePropagation(){}});
  assert.equal(clicks.at(-1),'season1');
  nowMs+=250;
  windowListeners.keydown({key:'ChannelUp',keyCode:427,preventDefault(){},stopImmediatePropagation(){}});
  assert.equal(clicks.at(-1),'season2');
})().catch(e=>{console.error(e);process.exit(1);});
"""
        subprocess.run([node, '-e', script, str(APP/'ps5-navigation.js')], check=True, timeout=10)


class ProviderSeekTests(unittest.TestCase):
    def test_provider_without_local_path_queues_seek(self):
        import shutil
        import subprocess
        compiler=shutil.which('clang') or shutil.which('cc')
        if not compiler:
            self.skipTest('No host C compiler')
        demux=(APP.parent/'tests/fixtures/nuvio_seek.c.txt').read_text()
        controller=('    if (!prospero_request_inplace_seek(targetSeconds, 0)) {\n'
                    '        return;\n'
                    '    }\n'
                    '    pp_playback_notify_seek_begin(&g_pp_pb, targetUs);')
        fixed,_=build.fix_provider_seek(demux,controller)
        harness=r"""
#include <assert.h>
#include <pthread.h>
static void *play_fmt=(void *)1;
static int video_stream_index=0,audio_stream_index=-1;
static char current_media_path[1]={0};
static double media_duration_sec=100,prospero_seek_target_seconds;
static int player_paused,controls_last_used_ms,prospero_seek_restore_paused,prospero_seek_pending;
static pthread_mutex_t prospero_seek_mutex=PTHREAD_MUTEX_INITIALIZER;
static int now_ms(void) {return 1;}
"""+fixed+r"""
int main(void) {
 (void)controls_last_used_ms;
 assert(current_media_path[0]==0);
 assert(prospero_request_inplace_seek(30,0)==1);
 assert(prospero_seek_pending==1 && prospero_seek_target_seconds==30 && player_paused);
 assert(prospero_request_inplace_seek(200,1)==1);
 assert(prospero_seek_target_seconds==99 && prospero_seek_restore_paused==1);
 play_fmt=0;prospero_seek_pending=0;player_paused=0;
 assert(prospero_request_inplace_seek(40,0)==0);
 assert(!prospero_seek_pending && !player_paused);
 play_fmt=(void *)1;video_stream_index=-1;
 assert(prospero_request_inplace_seek(40,0)==0);
 return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/'seek.c';source.write_text(harness)
            binary=Path(tmp)/'seek'
            subprocess.run([compiler,'-std=c11','-Wall','-Wextra','-Werror','-pthread',str(source),'-o',str(binary)],check=True,timeout=20)
            subprocess.run([str(binary)],check=True,timeout=10)

    def test_provider_seek_contract_move_is_refused(self):
        # v0.12.0 drops the demuxer's local-path requirement and resumes a
        # refused seek in the controller. A revision that restores the old
        # guard, or moves the controller contract, must stop the build.
        legacy=('int prospero_request_inplace_seek(double t, int r) {\n'
                '    if (\n'
                '        !play_fmt ||\n'
                '        (video_stream_index < 0 && audio_stream_index < 0) ||\n'
                '        !current_media_path[0]\n'
                '    ) {\n'
                '        return 0;\n'
                '    }\n'
                '    return 1;\n'
                '}')
        controller=('    if (!prospero_request_inplace_seek(targetSeconds, 0)) {\n'
                    '        return;\n'
                    '    }\n'
                    '    pp_playback_notify_seek_begin(&g_pp_pb, targetUs);')
        with self.assertRaises(RuntimeError):
            build.fix_provider_seek(legacy, controller)
        with self.assertRaises(RuntimeError):
            build.fix_provider_seek(
                '        (video_stream_index < 0 && audio_stream_index < 0)\n    ) {',
                'controller without the pinned anchors')


class LoopbackDiagnosticAdapterTests(unittest.TestCase):
    def test_proxy_reports_each_socket_stage_and_browser_connection(self):
        source = '''    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) { LOG("server: socket errno=%d", errno); return; }
    if (bind(fd, (struct sockaddr *)&a, sizeof a) != 0 || listen(fd, 16) != 0) {
        LOG("server: bind/listen 127.0.0.1:%d failed errno=%d", s_port, errno);
        close(fd);
        return;
    }
        int c = accept(s_listen_fd, NULL, NULL);
        if (c >= 0 && s_srv_stop) { close(c); break; }'''
        adapted = build.instrument_loopback_server(source)
        for result in ('socket failed errno=%d', 'socket ok fd=%d',
                       'bind failed port=%d errno=%d', 'bind ok 127.0.0.1:%d',
                       'listen failed port=%d errno=%d', 'listen ok port=%d',
                       'connection accepted'):
            self.assertIn(result, adapted)

    def test_proxy_diagnostic_refuses_moved_anchor(self):
        with self.assertRaises(RuntimeError):
            build.instrument_loopback_server('int fd = socket(AF_INET, SOCK_STREAM, 0);')

    def test_unpromoted_diagnostic_bypasses_only_the_missing_origin_preflight(self):
        source = '''    case P_CHECK:
        if (s_check_rc == 0) return;
        if (s_check_rc < 0) {
            char m[256];
'''
        adapted = build.bypass_loopback_origin_preflight(source)
        self.assertIn('preflight bypassed for unpromoted loopback diagnostic', adapted)
        self.assertNotIn('#ifdef NUVIO_UNPROMOTED_LOOPBACK_DIAGNOSTIC', adapted)
        self.assertIn('if (s_check_rc < 0) {\n            char m[256];', adapted)

    def test_unpromoted_diagnostic_refuses_moved_preflight_anchor(self):
        with self.assertRaises(RuntimeError):
            build.bypass_loopback_origin_preflight('case P_CHECK: break;')


class FFmpegProfileTests(unittest.TestCase):
    def test_profile_keeps_evo_minimum_and_drops_dav1d(self):
        # The FFmpeg stage must keep the components the port relies on, keep the
        # native AV1 decoder out, and keep the deliberate no-dav1d policy; a
        # drifted flag list would change format support silently.
        for flag in ('--disable-everything', '--enable-swscale', '--enable-network',
                     '--enable-openssl', '--enable-libxml2', '--enable-decoder=hevc',
                     '--enable-decoder=truehd', '--enable-demuxer=matroska',
                     '--enable-demuxer=hls', '--enable-protocol=crypto',
                     '--enable-parser=av1', '--enable-bsf=av1_frame_merge'):
            self.assertIn(flag, build.FFMPEG_FLAGS)
        self.assertNotIn('--enable-decoder=av1', build.FFMPEG_FLAGS)
        self.assertEqual([f for f in build.FFMPEG_FLAGS if 'dav1d' in f], [])


class ControlEvidenceTests(unittest.TestCase):
    def test_upload_success_does_not_mask_launch_refusal(self):
        import contextlib
        import io
        import types
        from unittest.mock import patch
        spec=importlib.util.spec_from_file_location('nuvio_install',APP/'install.py')
        installer=importlib.util.module_from_spec(spec)
        previous=sys.modules.get('build');sys.modules['build']=build
        try:spec.loader.exec_module(installer)
        finally:
            if previous is None:del sys.modules['build']
            else:sys.modules['build']=previous
        for text in ('NUVIO launch refused: close the running title', 'NUVIO launch_result=0x80940004', 'sent bytes'):
            result=types.SimpleNamespace(returncode=0,stdout=text,stderr='')
            with patch.object(installer.subprocess,'run',return_value=result),contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(RuntimeError):installer.helper(3,'fixture.invalid')
        result=types.SimpleNamespace(returncode=0,stdout='NUVIO launch_result=0x8018',stderr='')
        with patch.object(installer.subprocess,'run',return_value=result),contextlib.redirect_stdout(io.StringIO()):
            self.assertIn('0x8018',installer.helper(3,'fixture.invalid'))
        result=types.SimpleNamespace(returncode=0,stdout='NUVIO eboot stage=absent',stderr='')
        with patch.dict(installer.os.environ,{'PS5_READ_IDLE_TIMEOUT':'3'}), \
             patch.object(installer.subprocess,'run',return_value=result) as run, \
             contextlib.redirect_stdout(io.StringIO()):
            installer.helper(5,'fixture.invalid')
            self.assertEqual(run.call_args.kwargs['env']['PS5_READ_IDLE_TIMEOUT'],'60.0')
            self.assertGreater(run.call_args.kwargs['timeout'],60+5+30+10)
        with patch.dict(installer.os.environ,{'PS5_READ_IDLE_TIMEOUT':'120'}), \
             patch.object(installer.subprocess,'run',return_value=result) as run, \
             contextlib.redirect_stdout(io.StringIO()):
            installer.helper(5,'fixture.invalid')
            self.assertEqual(run.call_args.kwargs['env']['PS5_READ_IDLE_TIMEOUT'],'120.0')
            self.assertGreater(run.call_args.kwargs['timeout'],120+5+30+10)


class UpdateMetadataTests(unittest.TestCase):
    def test_update_allows_only_a_content_version_bump(self):
        import json
        import update
        before={'titleId':'PPSA99996','contentId':'UP9000-PPSA99996_00-NUVIOPS500000000',
                'contentVersion':'01.000.001','localizedParameters':{'en-US':{'titleName':'Nuvio'}}}
        after={**before,'contentVersion':'01.000.002'}
        self.assertTrue(update.safe_param_update(json.dumps(before).encode(),
                                                 json.dumps(after).encode()))
        with_music={**after,'pubtools':{'loudnessSnd0':'-28.00'}}
        self.assertTrue(update.safe_param_update(json.dumps(before).encode(),
                                                 json.dumps(with_music).encode()))
        self.assertTrue(update.safe_param_update(json.dumps(with_music).encode(),
                                                 json.dumps(with_music).encode()))
        for pubtools in ({'loudnessSnd0':'0.00'},
                         {'loudnessSnd0':'-28.00','other':1}, None):
            self.assertFalse(update.safe_param_update(
                json.dumps(before).encode(), json.dumps({**after,'pubtools':pubtools}).encode()))
        self.assertFalse(update.safe_param_update(json.dumps(with_music).encode(),
                                                  json.dumps(after).encode()))
        # EVO v0.12.0 adds the flexible-memory declaration with the update.
        with_memory={**after,'kernel':{'flexibleMemorySize':1073741824}}
        self.assertTrue(update.safe_param_update(json.dumps(before).encode(),
                                                 json.dumps(with_memory).encode()))
        self.assertFalse(update.safe_param_update(
            json.dumps(with_memory).encode(),
            json.dumps({**after,'kernel':{'flexibleMemorySize':2097152}}).encode()))
        self.assertFalse(update.safe_param_update(
            json.dumps(before).encode(),
            json.dumps({**after,'kernel':{'flexibleMemorySize':1048577}}).encode()))
        self.assertFalse(update.safe_param_update(
            json.dumps(before).encode(),
            json.dumps({**after,'kernel':{'flexibleMemorySize':1073741824,'other':1}}).encode()))
        for change in ({'titleId':'PPSA11111'},
                       {'contentId':'UP9000-PPSA11111_00-NUVIOPS500000000'},
                       {'localizedParameters':{'en-US':{'titleName':'Other'}}},
                       {'contentVersion':'01.000.000'}):
            self.assertFalse(update.safe_param_update(json.dumps(before).encode(),
                                                      json.dumps({**before,**change}).encode()))

    def test_console_eboot_report_requires_installed_backup_and_stage(self):
        import update
        installed='a'*64
        backup='a'*64
        stage='b'*64
        output=(f'NUVIO eboot installed bytes=100 sha256={installed}\n'
                f'NUVIO eboot backup bytes=100 sha256={backup}\n'
                f'NUVIO eboot stage bytes=101 sha256={stage}\n')
        self.assertEqual(update.parse_eboot_report(output), {
            'installed':(100,installed),'backup':(100,backup),'stage':(101,stage)})
        absent=output.replace(f'NUVIO eboot stage bytes=101 sha256={stage}',
                              'NUVIO eboot stage=absent')
        self.assertIsNone(update.parse_eboot_report(absent)['stage'])
        with self.assertRaises(RuntimeError):
            update.parse_eboot_report('NUVIO eboot installed=unknown')

    def test_update_remote_dirs_lists_parent_chain(self):
        import update
        self.assertEqual(update.remote_dirs('/data/homebrew/PPSA99996/assets/hui/sfx/focus_01.wav'),
                         ['/data','/data/homebrew','/data/homebrew/PPSA99996','/data/homebrew/PPSA99996/assets','/data/homebrew/PPSA99996/assets/hui','/data/homebrew/PPSA99996/assets/hui/sfx'])
        self.assertEqual(update.remote_dirs('/x.txt'), [])

    def test_update_allowlist_covers_evo_assets_and_keeps_the_native_set(self):
        import update
        reviewed=['eboot.bin','sce_sys/param.json','webui/app.bundle.js','webui/css/bundle.css',
                  'assets/rml/launch.rml','assets/hui/sfx/focus_01.wav',
                  'assets/hui/fonts/inter-regular.huifont',
                  'sce_sys/pic0.dds','sce_sys/pic1.dds','sce_sys/snd0.at9']
        self.assertTrue(update.changes_are_reviewed(reviewed))
        self.assertFalse(update.changes_are_reviewed(['sce_module/libc.prx']))
        self.assertFalse(update.changes_are_reviewed(['assets/icons/other.png']))
        self.assertFalse(update.changes_are_reviewed(['sce_sys/other.at9']))


class RouteResumeTests(unittest.TestCase):
    def test_ps5_retains_previous_route_across_player_and_reload(self):
        import subprocess
        import shutil
        import polish
        node=shutil.which('node')
        if not node:self.skipTest('Node unavailable')
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);target=root/'js/ui/navigation/routerMethods-02-complete-route-return-back-guard.js'
            target.parent.mkdir(parents=True)
            target.write_text((APP.parent/'tests/fixtures/router_resume.js.txt').read_text())
            target.write_text(polish.patch_resume_router(target.read_text()))
            script=r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const store=new Map(),ctx={__NUVIO_PS5__:true,Platform:{isWebOS:()=>false},LocalStore:{set:(k,v)=>store.set(k,v),get:(k,d)=>store.get(k)||d,remove:k=>store.delete(k)},WEBOS_RESUME_ROUTE_KEY:'resume',WEBOS_RESUME_ROUTE_TTL_MS:60000,WEBOS_NON_RESTORABLE_ROUTES:new Set(['player','stream','detail']),console};
const router=vm.runInNewContext('({'+fs.readFileSync(process.argv[1],'utf8')+'})',ctx);
router.routes={streams:{},stream:{},detail:{},player:{},home:{}};
router.persistWebOsResumeRoute('streams',{id:'fixture'});
router.persistWebOsResumeRoute('player',{});
let restored=router.consumeWebOsResumeRoute();assert.equal(restored.route,'streams');assert.equal(restored.params.id,'fixture');
router.persistWebOsResumeRoute('detail',{id:'title'});assert.equal(router.consumeWebOsResumeRoute().route,'detail');
router.persistWebOsResumeRoute('stream',{id:'title'});assert.equal(router.consumeWebOsResumeRoute().route,'stream');
store.get('resume').savedAt=Date.now()-61000;assert.equal(router.consumeWebOsResumeRoute(),null);
ctx.__NUVIO_PS5__=false;router.persistWebOsResumeRoute('home',{});assert.equal(store.size,0);
"""
            subprocess.run([node,'-e',script,str(target)],check=True,timeout=10)


class StreamSelectionTests(unittest.TestCase):
    def test_incremental_results_preserve_selection_and_completion(self):
        import polish
        import shutil
        import subprocess
        node = shutil.which('node')
        if not node:self.skipTest('Node unavailable')
        source = (APP.parent/'tests/fixtures/stream_selection.js.txt').read_text()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stream = root/'js/ui/screens/stream'
            stream.mkdir(parents=True)
            render = stream/'streamScreenMethods-09-render.js'
            load = stream/'streamScreenMethods-04-load-streams.js'
            render.write_text(source.split('function completeSelection()')[0])
            load.write_text('function completeSelection()'+source.split('function completeSelection()')[1])
            polish.patch_stream_selection(root)
            script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const ctx={__NUVIO_PS5__:true,clamp:(n,l,h)=>Math.min(h,Math.max(l,n))};vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1],'utf8')+fs.readFileSync(process.argv[2],'utf8'),ctx);
for(const total of [50,100,101,130]) {
 const b=Array.from({length:total-10},(_,i)=>({id:'B-'+i,addonName:'B'}));
 const a=Array.from({length:10},(_,i)=>({id:'A-'+i,addonName:'A'}));
 const s={streams:b,renderedStreamListStreams:b,renderedStreamFocusStreams:b,addonFilter:'all',params:{},
  focusState:{zone:'card',row:8,action:'native'},streamVirtualized:b.length>100,
  streamVirtualModel:{keys:b.map(x=>x.id)},getStreamVirtualKeys:xs=>xs.map(x=>x.id),
  getFilteredStreams(filter=this.addonFilter){return filter==='all'?this.streams:this.streams.filter(x=>x.addonName===filter);},
  shouldUseStreamVirtualization:xs=>xs.length>100};
 s.streams=[...a,...b];ctx.renderSelection.call(s);
 assert.equal(s.getFilteredStreams()[s.focusState.row].id,'B-8');
 s.renderedStreamListStreams=s.streams;s.renderedStreamFocusStreams=s.streams;s.streamVirtualized=total>100;
 s.streamVirtualModel={keys:s.streams.map(x=>x.id)};
 // Navigation uses row, not index. Completion must retain the current row.
 s.focusState={zone:'card',row:18,action:'native'};s.params.preferredStreamId='A-2';
 ctx.completeSelection.call(s);ctx.renderSelection.call(s);
 assert.equal(s.getFilteredStreams()[s.focusState.row].id,'B-8');assert.equal(s.focusState.action,'native');
 // Aggregate completion still honors the initial preferred source.
 s.focusState={zone:'filter',index:0};ctx.completeSelection.call(s);
 assert.equal(s.streams[s.focusState.row].id,'A-2');
 // Intentional filter changes must not restore a different list's old key.
 s.addonFilter='A';s.streamVirtualFocusReset=true;s.focusState={zone:'card',row:0};
 ctx.renderSelection.call(s);assert.equal(s.getFilteredStreams()[s.focusState.row].id,'A-0');
 s.streamVirtualFocusReset=false;s.renderedStreamListStreams=s.streams;
 s.focusState={zone:'filter',index:1};ctx.renderSelection.call(s);
 assert.equal(s.focusState.zone,'filter');assert.equal(s.focusState.index,1);
}
"""
            subprocess.run([node,'-e',script,str(render),str(load)],check=True,timeout=10)


class CollectionSourceTests(unittest.TestCase):
    def test_nullable_rating_filters_survive_repeated_normalization(self):
        import re
        import shutil
        import subprocess
        from tests.test_subtitle_handoff import frontend_file
        node=shutil.which('node')
        if not node:self.skipTest('Node unavailable')
        # The upstream normalizer supersedes our old Number(null) patch.
        source=frontend_file('js/data/local/collectionsStore.js')
        source=re.sub(r'^import .*;\s*$', '', source, flags=re.M)
        script=r"""
const vm=require('vm'),assert=require('assert');
const ctx={createProfileScopedStore:()=>({})};vm.createContext(ctx);
vm.runInContext(process.argv[1].replace(/^export /mg,''),ctx);
for(const [input,expected] of [
 [undefined,[null,null,null]], [null,[null,null,null]],
 [{voteAverageGte:null,voteAverageLte:null,voteCountGte:null},[null,null,null]],
 [{voteAverageGte:0,voteAverageLte:0,voteCountGte:0},[0,0,0]],
 [{voteAverageGte:'6.75',voteAverageLte:8.25,voteCountGte:123.9},[6.75,8.25,123]],
 [{voteAverageGte:7.5,voteAverageLte:null,voteCountGte:321},[7.5,null,321]]
]) {
 let folder={sources:[{provider:'tmdb',tmdbSourceType:'DISCOVER',
  filters:input==null?input:{...input,withGenres:'18,9648',releaseDateGte:'2026-01-01'}}]};
 for(let pass=0;pass<4;pass++) {
  folder={sources:ctx.getCollectionFolderSources(JSON.parse(JSON.stringify(folder)))};
  const f=folder.sources[0].filters;
  assert.deepStrictEqual([f.voteAverageGte,f.voteAverageLte,f.voteCountGte],expected);
  if(input!=null) {
   assert.equal(f.withGenres,'18,9648');assert.equal(f.releaseDateGte,'2026-01-01');
  }
 }
}
"""
        subprocess.run([node,'-e',script,source],check=True,timeout=10)


class UIIndexTests(unittest.TestCase):
    def test_runtime_config_keeps_public_login_and_metadata_without_other_credentials(self):
        import json
        import re
        import zipfile
        from unittest.mock import patch
        official = {
            'NUVIO_SUPABASE_URL': 'https://auth.example.invalid',
            'NUVIO_SUPABASE_ANON_KEY': 'sb_publishable_test_fixture',
            'NUVIO_SUPABASE_FALLBACK_URL': '',
            'TV_LOGIN_WEB_BASE_URL': 'https://example.invalid/tv-login',
            'DEVICE_LOGIN_WEB_BASE_URL': 'https://example.invalid/link',
            'AVATAR_PUBLIC_BASE_URL': 'https://example.invalid/avatars',
            'TMDB_API_KEY': 'tmdb_test_fixture',
            'TRAKT_CLIENT_ID': 'trakt_test_fixture',
            'TRAKT_CLIENT_SECRET': 'trakt_secret_test_fixture',
            'UNRELATED_CLIENT_SECRET': 'never_copy_this_fixture'
        }
        with tempfile.TemporaryDirectory() as tmp:
            ui=Path(tmp)/'ui';ui.mkdir()
            (ui/'index.html').write_text('<html><head><title>Nuvio</title></head><body></body></html>')
            (ui/'nuvio.env.js').write_text('var values = '+json.dumps(dict.fromkeys(official,''))+';')
            package=Path(tmp)/'official.zip'
            with zipfile.ZipFile(package,'w') as z:
                z.writestr('nuvio.env.js','var values = '+json.dumps(official)+';')
            with patch.object(build,'fetch',return_value=(None,package)):
                build.configure_ui(ui)
            configured=json.loads(re.search(r'var values = (\{.*?\});',(ui/'nuvio.env.js').read_text(),re.S)[1])
            for name,value in official.items():
                self.assertEqual(configured[name],'' if name=='UNRELATED_CLIENT_SECRET' else value,name)

    def test_ps5_index_paints_black_before_the_app_css(self):
        source=('<!doctype html>\n<html lang="en">\n  <head>\n'
                '    <title>Nuvio</title>\n'
                '    <link rel="stylesheet" href="css/bundle.css" />\n  </head>\n  <body></body>\n</html>\n')
        html=build.patch_index(source)
        self.assertIn('<title>Nuvio Pro</title>',html)
        self.assertNotIn('<title>Nuvio</title>',html)
        self.assertIn('cursor:none!important',html)
        self.assertLess(html.index('cursor:none!important'),html.index('css/bundle.css'))
        self.assertLess(html.index('background-color:#000'),html.index('css/bundle.css'))
        self.assertEqual(html.count('ps5-input.js'),1)
        self.assertLess(html.index('ps5-input.js'),html.index('</head>'))

    def test_ps5_index_keeps_the_stylesheet_render_blocking(self):
        source=('<html>\n  <head>\n'
                '    <title>Nuvio</title>\n'
                '    <link rel="stylesheet" href="css/bundle.css" />\n  </head>\n'
                '  <body></body>\n</html>\n')
        html=build.patch_index(source)
        # The console's browser renders Nuvio unstyled when the sheet loads
        # through a media switch, so the plain blocking link must survive.
        self.assertIn('<link rel="stylesheet" href="css/bundle.css" />',html)
        self.assertNotIn('media="print"',html)

    def test_ps5_index_refuses_moved_or_repeated_anchors(self):
        with self.assertRaises(RuntimeError):
            build.patch_index('<html><body>no head</body></html>')
        with self.assertRaises(RuntimeError):
            build.patch_index('<head></head><script src="ps5-input.js"></script>')


class PlayerBackTests(unittest.TestCase):
    def test_nuvio_back_stops_session_native_back_retains_confirmation(self):
        import subprocess
        import shutil
        import polish
        compiler=shutil.which('clang++') or shutil.which('c++')
        if not compiler:self.skipTest('No host C++ compiler')
        fixed=polish.fix_player_back((APP.parent/'tests/fixtures/player_back.cpp.txt').read_text())
        body='\n'.join(l for l in fixed.splitlines() if not l.startswith('#include'))
        source=r"""
#include <cassert>
#include <cstdint>
namespace PadButtons { const uint32_t Circle=1; }
enum class ScreenId { ExitConfirm };
int nativeRequested=0;int evo_webui_native_requested(){return nativeRequested;}
struct Playback {int stopped=0;void stopPlayback(){stopped++;}} pb;
struct Screens {int returned=0,confirmed=0;void returnFromPlayback(){returned++;}void navigateTo(ScreenId){confirmed++;}} sm;
bool back(uint32_t pressed, Playback* playback, Screens* screenMgr) {
"""+body+r"""
return false;
}
int main(){
 assert(back(1,&pb,&sm));assert(pb.stopped==1 && sm.returned==1 && sm.confirmed==0);
 nativeRequested=1;assert(back(1,&pb,&sm));assert(pb.stopped==1 && sm.returned==1 && sm.confirmed==1);
 nativeRequested=0;assert(back(1,&pb,nullptr));assert(pb.stopped==2);
 assert(!back(0,&pb,&sm));assert(pb.stopped==2);
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'back.cpp';p.write_text(source);binary=Path(tmp)/'back'
            subprocess.run([compiler,'-std=c++17','-Wall','-Wextra','-Werror',str(p),'-o',str(binary)],check=True,timeout=20)
            subprocess.run([str(binary)],check=True,timeout=10)


class UIServerTests(unittest.TestCase):
    """Exercise the console UI server's path, MIME and HTTP behavior on the host."""

    def test_path_confinement_mime_and_http_serve(self):
        import shutil
        import subprocess
        import time
        compiler=shutil.which('clang') or shutil.which('cc')
        if not compiler:
            self.skipTest('No host C compiler')
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'webui'
            (root/'css').mkdir(parents=True)
            (root/'index.html').write_bytes(b'<html>NUVIO</html>')
            (root/'css'/'bundle.css').write_bytes(b'body{color:#000}')
            harness=Path(tmp)/'harness.c'
            harness.write_text('#include "'+str(APP/'ui_server.c')+'"\n'+r'''
#include <assert.h>
#include <stdlib.h>
#include <string.h>
int main(int argc, char **argv) {
    char out[4096];
    assert(nuvio_ui_path("/root","/",out,sizeof out)==0 && !strcmp(out,"/root/index.html"));
    assert(nuvio_ui_path("/root","/css/bundle.css",out,sizeof out)==0 && !strcmp(out,"/root/css/bundle.css"));
    assert(nuvio_ui_path("/root","/index.html?v=1",out,sizeof out)==0 && !strcmp(out,"/root/index.html"));
    assert(nuvio_ui_path("/root","/sub/",out,sizeof out)==0 && !strcmp(out,"/root/sub/index.html"));
    assert(nuvio_ui_path("/root","/a/./b",out,sizeof out)==0 && !strcmp(out,"/root/a/b"));
    assert(nuvio_ui_path("/root","/%2e%2e/secret",out,sizeof out)!=0);
    assert(nuvio_ui_path("/root","/a/../../secret",out,sizeof out)!=0);
    assert(nuvio_ui_path("/root","/a%00b",out,sizeof out)!=0);
    assert(strstr(nuvio_ui_mime("css/bundle.css"),"text/css")!=NULL);
    assert(strstr(nuvio_ui_mime("app.bundle.js"),"javascript")!=NULL);
    assert(!strcmp(nuvio_ui_mime("x.bin"),"application/octet-stream"));
    if (argc > 2) {
        if (nuvio_ui_server_open(argv[1], atoi(argv[2])) != 0) return 1;
        for (;;) nuvio_ui_server_poll(250);
    }
    return 0;
}
''')
            binary=Path(tmp)/'harness'
            subprocess.run([compiler,'-std=c11','-Wall','-Wextra','-Werror','-pthread',str(harness),'-o',str(binary)],check=True,timeout=20)
            subprocess.run([str(binary)],check=True,timeout=10)
            server=subprocess.Popen([str(binary),str(root),'45917'])
            try:
                base='http://127.0.0.1:45917'
                for _ in range(60):
                    try:
                        with urllib.request.urlopen(base+'/css/bundle.css',timeout=0.5) as response:
                            self.assertEqual(response.read(),b'body{color:#000}')
                            self.assertEqual(response.headers['Content-Type'],'text/css; charset=utf-8')
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    self.fail('server did not answer')
                with urllib.request.urlopen(base+'/',timeout=1) as response:
                    self.assertEqual(response.read(),b'<html>NUVIO</html>')
                with self.assertRaises(urllib.error.HTTPError) as exc:
                    urllib.request.urlopen(base+'/%2e%2e/secret',timeout=1)
                self.assertEqual(exc.exception.code,403)
                with self.assertRaises(urllib.error.HTTPError) as exc:
                    urllib.request.urlopen(base+'/missing.js',timeout=1)
                self.assertEqual(exc.exception.code,404)
            finally:
                server.terminate()
                server.wait(timeout=5)


class PlaybackProfileReturnTests(unittest.TestCase):
    def test_restored_search_back_reaches_home_after_closing_actions(self):
        import polish
        import subprocess
        original='({consumeBackRequest() {\n      return this.closePosterOptionsMenu();\n}})'
        script=r'''
const vm=require('vm'),assert=require('assert');
for(const ps5 of [true,false])for(const stacked of [true,false]) {
 const context={__NUVIO_PS5__:ps5,Router:{stack:stacked?['detail']:[],current:'search',
 navigate(route){this.current=route;}}};vm.createContext(context);
 const screen=vm.runInContext(process.argv[1],context);
 screen.closePosterOptionsMenu=()=>true;
 assert.equal(screen.consumeBackRequest(),true);assert.equal(context.Router.current,'search');
 screen.closePosterOptionsMenu=()=>false;
 assert.equal(screen.consumeBackRequest(),ps5&&!stacked);
 assert.equal(context.Router.current,ps5&&!stacked?'home':'search');
}
'''
        subprocess.run(['node','-e',script,polish.patch_search_back(original)],check=True,timeout=10)

    def test_restored_detail_back_reaches_home_without_skipping_overlays_or_search(self):
        import polish
        import shutil
        import subprocess
        node=shutil.which('node')
        if not node:self.skipTest('Node unavailable')
        source=(APP.parent/'tests/fixtures/detail_back.js.txt').read_text()
        script=r"""
const vm=require('vm'),assert=require('assert');
function boot(ps5,stack=[],params={}) {
 const ctx={__NUVIO_PS5__:ps5,Router:{current:'detail',stack,
  navigate(route){this.current=route;}}};
 vm.createContext(ctx);
 const screen=vm.runInContext(process.argv[1],ctx);screen.params=params;
 return {ctx,screen};
}
let {ctx,screen}=boot(true);
screen.heroPlayMenu={};screen.closeHeroMenus=()=>{screen.heroPlayMenu=null;};
assert.equal(screen.consumeBackRequest(),true);assert.equal(ctx.Router.current,'detail');
assert.equal(screen.heroPlayMenu,null); // First Back dismisses actions, not the page.
assert.equal(screen.consumeBackRequest(),true);assert.equal(ctx.Router.current,'home');
({ctx,screen}=boot(true,[],{returnToSearchOnBack:true}));
assert.equal(screen.consumeBackRequest(),true);assert.equal(ctx.Router.current,'search');
for(const [ps5,stack] of [[true,[{route:'folderDetail',params:{folderId:'fixture'}}]],[false,[]]]) {
 ({ctx,screen}=boot(ps5,stack));
 assert.equal(screen.consumeBackRequest(),false);assert.equal(ctx.Router.current,'detail');
}
({ctx,screen}=boot(false,[],{returnHomeOnBack:true}));
assert.equal(screen.consumeBackRequest(),true);assert.equal(ctx.Router.current,'home');
// Recreated Search has no Home predecessor. Returning from a result must
// consume the existing Search entry, not leave it behind as its own parent.
for(const parent of [[],[{route:'home',params:{}}]]) {
 ({ctx,screen}=boot(true,[...parent,{route:'search',params:{query:'Arrival'}}],{returnToSearchOnBack:true}));
 ctx.Router.popToExistingRoute=function(route) {
  if(this.stack.at(-1)?.route!==route)return false;
  this.stack.pop();this.current=route;return true;
 };
 assert.equal(screen.consumeBackRequest(),true);assert.equal(ctx.Router.current,'search');
 const search=vm.runInContext(process.argv[2],ctx);
 search.closePosterOptionsMenu=()=>false;
 if(!search.consumeBackRequest())ctx.Router.current=ctx.Router.stack.pop()?.route||'home';
 assert.equal(ctx.Router.current,'home');
}
"""
        search='({consumeBackRequest() {\n      return this.closePosterOptionsMenu();\n}})'
        subprocess.run([node,'-e',script,polish.patch_detail_back(source),
                        polish.patch_search_back(search)],check=True,timeout=10)
        with self.assertRaises(RuntimeError):
            polish.patch_detail_back('changed upstream')

    def test_browser_recreation_preserves_profile_and_route_once(self):
        import subprocess
        import shutil
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const code=fs.readFileSync(process.argv[1],'utf8');
const decision=fs.readFileSync(process.argv[2],'utf8').replace(
 'if (hasSelectedProfileThisSession) {',
 'if (hasSelectedProfileThisSession || await canResumePs5Playback()) {');
const store=new Map();let active='2';
const profiles=[{id:'1'},{id:'2'}];store.set('profiles',profiles);
const boot=(search='',ps5=true)=>{
 const ctx={__NUVIO_PS5__:ps5,URLSearchParams,window:{location:{search}},
 LocalStore:{get:(k,d)=>store.has(k)?store.get(k):d,set:(k,v)=>store.set(k,v),remove:k=>store.delete(k)},
 ProfileManager:{getActiveProfileId:()=>active,getProfiles:async()=>profiles,
 isRememberLastProfileEnabled:()=>false,hasEverSelectedProfile:()=>true},
 ProfileSyncService:{pullProfileLockStates:async()=>({'2':true})},
 Router:{isWebOsResumeRouteRestorable:r=>['detail','stream','home','search'].includes(r)},console};
 vm.createContext(ctx);vm.runInContext('let hasSelectedProfileThisSession=false;'+code+decision,ctx);return ctx;
};
(async()=>{
 let ctx=boot();assert.equal((await ctx.shouldShowProfileSelection()).show,true);
 store.set('webos_last_resume_route',{route:'detail',params:{id:'movie'},savedAt:1});
 ctx.__nuvioSavePlaybackReturn();
 // Return after a two-hour movie, with remember-last-profile disabled and a PIN.
 store.get('ps5_playback_return').savedAt=Date.now()-2*60*60*1000;
 ctx=boot('?nuvioPlaybackReturn=1');
 assert.equal((await ctx.shouldShowProfileSelection()).show,false);
 assert.equal(store.get('webos_last_resume_route').params.id,'movie');
 assert(Date.now()-store.get('webos_last_resume_route').savedAt<1000);
 assert.equal(store.has('ps5_playback_return'),false);
 assert.equal((await boot().shouldShowProfileSelection()).show,true);
 // Native return restores browsing, not the one-shot playback intent. Keep
 // content/resume parameters and user settings while suppressing auto entry.
 for (const route of ['stream','detail','home']) {
   const params={itemId:'film-37',videoId:'episode-4',resumePositionMs:123000,
     manualSelection:false,continueWatchingBackHome:true,playOnLoad:true,autoOpenContinueWatching:true};
   store.set('webos_last_resume_route',{route,params,savedAt:1});
   ctx=boot();ctx.__nuvioSavePlaybackReturn();
   const snapshot=store.get('ps5_playback_return').resume;
   assert.equal(await boot('?nuvioPlaybackReturn=1').canResumePs5Playback(),true);
   const restored=store.get('webos_last_resume_route');
   assert.equal(restored.route,route);assert.equal(restored.params.itemId,'film-37');
   assert.equal(restored.params.videoId,'episode-4');assert.equal(restored.params.resumePositionMs,123000);
   assert.equal(restored.params.continueWatchingBackHome,true);
   if(route==='stream') assert.equal(restored.params.manualSelection,true);
   else if(route==='detail') {
     assert(!restored.params.playOnLoad);assert(!restored.params.autoOpenContinueWatching);
   } else assert.deepEqual(restored.params,params);
   assert.equal(snapshot.params.manualSelection,false);assert.equal(snapshot.params.playOnLoad,true);
 }
 // A cold title launch cannot reuse a leftover handoff snapshot.
 ctx.__nuvioSavePlaybackReturn();assert.equal((await boot().shouldShowProfileSelection()).show,true);
 // The diagnostic returns to the same selected profile and saved Search query.
 store.set('webos_last_resume_route',{route:'search',params:{query:'Amélie & 東京'},savedAt:1});
 ctx.__nuvioSavePlaybackReturn();
 const searchReturn=boot('?nuvioPlaybackReturn=1&nuvioImeComparisonReturn=1');
 assert.equal((await searchReturn.shouldShowProfileSelection()).show,false);
 assert.equal(store.get('webos_last_resume_route').route,'search');
 assert.equal(store.get('webos_last_resume_route').params.query,'Amélie & 東京');
 // A changed or deleted profile cannot inherit the previous selection.
 ctx.__nuvioSavePlaybackReturn();active='1';
 assert.equal(await boot('?nuvioPlaybackReturn=1').canResumePs5Playback(),false);
 active='2';ctx.__nuvioSavePlaybackReturn();profiles.pop();
 assert.equal(await boot('?nuvioPlaybackReturn=1').canResumePs5Playback(),false);
 profiles.push({id:'2'});ctx.__nuvioSavePlaybackReturn();
 store.get('ps5_playback_return').savedAt=Date.now()-25*60*60*1000;
 assert.equal(await boot('?nuvioPlaybackReturn=1').canResumePs5Playback(),false);
 ctx.__nuvioSavePlaybackReturn();
 assert.equal(await boot('?nuvioPlaybackReturn=1',false).canResumePs5Playback(),false);
 // Guest startup uses the same predicate, independently of remember-profile.
 ctx=boot();ctx.__nuvioSavePlaybackReturn();
 assert.equal(await boot('?nuvioPlaybackReturn=1').canResumePs5Playback(),true);
})().catch(e=>{console.error(e);process.exit(1)});
"""
        subprocess.run([node, '-e', script, str(APP/'ps5-resume.js'),
                        str(APP.parent/'tests/fixtures/app_profile_return.js.txt')],
                       check=True, timeout=10)

    def test_native_hook_saves_before_handoff_and_marks_only_nuvio_return(self):
        import json
        import polish
        import subprocess
        source = '''" function go(t){if(done)return;done=1;saveNow(1);"
"  fetch('/evo/play?url='+encodeURIComponent(abs)+'&title='+encodeURIComponent(t||'')+"
"   '&return='+encodeURIComponent(good));}"'''
        fixed = polish.fix_playback_handoff(source)
        # These C string literals also use JSON-compatible escaping. Decoding
        # them executes exactly the JavaScript emitted by the native hook.
        hook = ''.join(json.loads(line) for line in fixed.splitlines())
        script = r"""
const vm=require('vm'),assert=require('assert');
(async()=>{
for(const nuvio of [true,false]){
 const order=[];let request;
 const ctx={NUVIO:nuvio,done:0,good:'http://127.0.0.1:8686/?existing=1#page',
 location:{href:'http://127.0.0.1:8686/'},abs:'https://fixture.invalid/video',
 window:{__nuvioSavePlaybackReturn:()=>{order.push('profile');return 'session-73';},__nuvioPlaybackStartSeconds:()=>371.664},URL,encodeURIComponent,
 saveNow:kind=>{assert.equal(kind,1);order.push('storage');},
 fetch:url=>{order.push('play');request=url}};
 ctx.window.__nuvioPlaybackNextPolicy=session=>{assert.equal(session,'session-73');return '1,3,p,0.99';};
 vm.createContext(ctx);vm.runInContext(process.argv[1],ctx);ctx.go('Title');
 await new Promise(resolve=>setImmediate(resolve));
 const query=new URL(request,ctx.location.href).searchParams;
 const back=new URL(query.get('return'));
 assert.equal(query.get('start'),nuvio?'371.664':'0');
 assert.equal(query.get('next'),nuvio?'1,3,p,0.99':'');
 assert.equal(query.get('session'),nuvio?'session-73':'');
 assert.equal(back.searchParams.get('nuvioPlaybackReturn'),nuvio?'1':null);
 assert.equal(back.searchParams.get('existing'),'1');assert.equal(back.hash,'#page');
 assert.deepEqual(order,nuvio?['profile','storage','play']:['storage','play']);
 ctx.go('again');assert.equal(order.length,nuvio?3:2);
}
// The live route points at player while history still describes stream.
const ctx={__NUVIO_PS5__:true,LocalStore:{get:()=>null,remove(){}},
 Router:{current:'player',currentParams:{}},history:{state:{route:'stream',params:{resumePositionMs:999000}}}};
vm.createContext(ctx);vm.runInContext(require('fs').readFileSync(process.argv[2],'utf8'),ctx);
for(const [params,expected] of [
 [{resumePositionMs:371664},371.664],
 [{resumePositionMs:371664,startFromBeginning:true},0],
 [{resumePositionMs:0,resumeProgressPercent:23,resumeDurationMs:7200000},1656],
 [{resumePositionMs:371664,resumeProgressPercent:23,resumeDurationMs:7200000},371.664],
 [{resumeProgressPercent:23},0],
 [{resumePositionMs:-100,resumeProgressPercent:Infinity,resumeDurationMs:7200000},0],
 [{resumePositionMs:Infinity},0],
 [{},0]
]){
 ctx.Router.currentParams=params;
 assert.equal(ctx.__nuvioPlaybackStartSeconds(),expected,JSON.stringify(params));
}
ctx.Router.currentParams={resumePositionMs:371664};ctx.Router.current='stream';
assert.equal(ctx.__nuvioPlaybackStartSeconds(),0);
ctx.Router.current='player';ctx.__NUVIO_PS5__=false;
assert.equal(ctx.__nuvioPlaybackStartSeconds(),0);
// Native playback waits for the session-scoped presentation POST, and never
// launches after either stale preparation or a failed POST. Failure/stale also
// resets sent so a subsequent stream launch is not locked out for 30 seconds.
for(const outcome of ['ok','post-failed','stale','play-failed']) {
 const events=[];let release;
 const context={NUVIO:true,done:0,sent:1,good:'http://fixture.invalid/',
  location:{href:'http://fixture.invalid/'},abs:'https://fixture.invalid/video',URL,encodeURIComponent,
  window:{__nuvioPreparePresentation:async()=>outcome==='stale'?null:true,
   __nuvioSavePlaybackReturn:()=>{events.push('save');return 'session-42';},
   __nuvioSendPresentation:session=>{assert.equal(session,'session-42');events.push('post');
    return new Promise(resolve=>release=resolve);}},
  saveNow:()=>events.push('storage'),
  fetch:()=>{events.push('play');return outcome==='play-failed'?Promise.resolve({ok:false}):undefined;}};
 vm.createContext(context);vm.runInContext(process.argv[1],context);context.go('Title');
 await new Promise(setImmediate);
 if(outcome==='stale') {assert.deepEqual(events,[]);assert.equal(context.sent,0);assert.equal(context.done,0);continue;}
 assert.deepEqual(events,['save','storage','post']);
 release(outcome==='ok'||outcome==='play-failed');await new Promise(setImmediate);
 assert.deepEqual(events,outcome==='post-failed'?['save','storage','post']:['save','storage','post','play']);
 assert.equal(context.sent,outcome==='ok'?1:0);
 assert.equal(context.done,outcome==='ok'?1:0);
}
})().catch(e=>{console.error(e);process.exit(1)});
"""
        subprocess.run(['node', '-e', script, hook, str(APP/'ps5-resume.js')], check=True, timeout=10)
        with self.assertRaises(RuntimeError):
            polish.fix_playback_handoff('changed upstream')

    def test_native_progress_returns_to_its_profile_and_exact_episode(self):
        import subprocess
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const resume=fs.readFileSync(process.argv[1],'utf8');
const progress=fs.readFileSync(process.argv[2],'utf8');
const next=fs.readFileSync(process.argv[3],'utf8');
const store=new Map([['profiles',[{id:'2'},{id:'7'}]]]),records=new Map();
let active='7',report={positionMs:2173500,durationMs:3600000},status=200;
const episode={itemId:'tt102938',itemType:'series',videoId:'tt102938:2:5',season:2,episode:5,
 title:'Series',episodeTitle:'Episode five',streamIdentity:{source:'selected-addon'}};
let playbackContext=episode;
const boot=(search='?nuvioPlaybackReturn=1')=>{
 const ctx={__NUVIO_PS5__:true,URLSearchParams,AbortController,setTimeout,clearTimeout,encodeURIComponent,
 window:{location:{search}},console,
 LocalStore:{get:(k,d)=>store.has(k)?structuredClone(store.get(k)):d,
 set:(k,v)=>store.set(k,structuredClone(v)),remove:k=>store.delete(k)},
 ProfileManager:{getActiveProfileId:()=>active},
 Router:{current:'player',getCurrentScreen:()=>({buildDetailRouteParamsFromPlayer:()=>({
  itemId:playbackContext.itemId,itemType:playbackContext.itemType,preferredSeason:playbackContext.season,
  playOnLoad:true,autoOpenContinueWatching:true
 })}),isWebOsResumeRouteRestorable:()=>false},
 PlayerSettingsStore:{get:()=>({autoplayNextEpisode:true})},
 PlayerController:{createProgressContext:()=>structuredClone(playbackContext),
 flushProgress:async(positionMs,durationMs,clear,context)=>{
 records.set(`${active}:${context.itemId}:${context.season}:${context.episode}`,
 {...context,positionMs,durationMs});
 }},fetch:async url=>{
  assert.equal(new URL(url,'http://fixture.invalid').searchParams.get('session'),store.get('ps5_native_progress').session);
  return {status,ok:status===200,json:async()=>report};
 }};
 vm.createContext(ctx);vm.runInContext(resume+'\n'+progress+'\n'+next,ctx);return ctx;
};
(async()=>{
 const ctx=boot();ctx.__nuvioSavePlaybackReturn();
 await boot().restorePs5PlaybackProgress();
 const saved=records.get('7:tt102938:2:5');
 assert.equal(saved.positionMs,2173500);assert.equal(saved.durationMs,3600000);
 assert.equal(saved.videoId,'tt102938:2:5');assert.equal(saved.episodeTitle,'Episode five');
 assert.equal(saved.streamIdentity.source,'selected-addon');assert.equal(records.size,1);
 assert(!store.has('ps5_native_progress'));
 // A live finished report authorizes the next route only after saving progress.
 ctx.__nuvioSavePlaybackReturn();store.get('ps5_native_progress').next={params:episode};
 report.nextEpisode=2;const live=boot();await live.restorePs5PlaybackProgress();
 assert.equal(live.__nuvioTakeNextEpisodeRoute().videoId,'tt102938:2:5');
 // Explicit Back wins over next episode, including movies with no next policy.
 for(const context of [episode,{itemId:'movie-37',itemType:'movie',videoId:'movie-37'}]) {
  playbackContext=context;ctx.__nuvioSavePlaybackReturn();
  report={positionMs:0,durationMs:0,returnToDetail:true,nextEpisode:2};
  const returned=boot();await returned.restorePs5PlaybackProgress();
  const detail=returned.__nuvioTakePlaybackDetailRoute();
  assert.equal(detail.itemId,context.itemId);assert.equal(detail.itemType,context.itemType);
  assert.equal(detail.preferredSeason,context.season);
  assert.equal(detail.ps5ReturnEpisodeVideoId,context.season!=null?context.videoId:null);
  assert(!detail.playOnLoad);assert(!detail.autoOpenContinueWatching);
  assert.equal(returned.__nuvioTakePlaybackDetailRoute(),null);
  assert.equal(returned.__nuvioTakeNextEpisodeRoute(),null);
  ctx.__nuvioSavePlaybackReturn();const cold=boot('');await cold.restorePs5PlaybackProgress();
  assert.equal(cold.__nuvioTakePlaybackDetailRoute(),null);
  ctx.__nuvioSavePlaybackReturn();const changed=boot();await changed.restorePs5PlaybackProgress();
  active='2';assert.equal(changed.__nuvioTakePlaybackDetailRoute(),null);active='7';
 }
 playbackContext=episode;report={positionMs:2173500,durationMs:3600000};
 // A later profile, deleted profile or stale session must not inherit a report.
 for(const change of ['profile','session','deleted']){
  ctx.__nuvioSavePlaybackReturn();records.clear();
  if(change==='profile')active='2';
  if(change==='session')store.get('ps5_native_progress').session='previous-session';
  if(change==='deleted')store.set('profiles',[{id:'2'}]);
  await boot().restorePs5PlaybackProgress();
  assert.equal(records.size,0,change);active='7';store.set('profiles',[{id:'2'},{id:'7'}]);
 }
 // Cold recovery has no return-URL/route TTL and never bypasses profile selection.
 ctx.__nuvioSavePlaybackReturn();
 store.get('ps5_native_progress').next={params:episode};
 store.get('ps5_playback_return').savedAt-=48*60*60*1000;
 let cold=boot('');assert.equal(cold.canResumePs5Playback(),false);
 await cold.__nuvioRestorePlaybackProgress();
 assert.equal(cold.__nuvioTakeNextEpisodeRoute(),null);
 assert.equal(records.get('7:tt102938:2:5').positionMs,2173500);records.clear();
 // Selecting another profile leaves recovery pending until its owner is chosen.
 ctx.__nuvioSavePlaybackReturn();active='2';cold=boot('');
 await cold.__nuvioRestorePlaybackProgress();assert.equal(records.size,0);
 assert(store.has('ps5_native_progress'));active='7';
 await cold.__nuvioRestorePlaybackProgress();
 assert.equal(records.get('7:tt102938:2:5').positionMs,2173500);records.clear();
 // A profile change while the native response is in flight is also rejected.
 ctx.__nuvioSavePlaybackReturn();let pending=boot();
 pending.fetch=async()=>{active='2';return {status:200,ok:true,json:async()=>report}};
 await pending.restorePs5PlaybackProgress();assert.equal(records.size,0);active='7';
 // Failed starts and malformed timing cannot erase prior progress or mark watched.
 for(const value of [{positionMs:0,durationMs:3600000},{positionMs:NaN,durationMs:3600000},
                     {positionMs:300000,durationMs:-1}]){
  report=value;ctx.__nuvioSavePlaybackReturn();await boot().restorePs5PlaybackProgress();
  assert.equal(records.size,0);
 }
 status=204;ctx.__nuvioSavePlaybackReturn();await boot().restorePs5PlaybackProgress();
 assert.equal(records.size,0);assert(!store.has('ps5_native_progress'));
 assert(!store.has('ps5_playback_return'));
 // Failed transport keeps the return identity across browser recreation.
 status=503;ctx.__nuvioSavePlaybackReturn();await boot().restorePs5PlaybackProgress();
 assert(store.has('ps5_native_progress'));assert(store.has('ps5_playback_return'));
 status=200;report={positionMs:321987,durationMs:3600000};
 await boot().restorePs5PlaybackProgress();
 assert.equal(records.get('7:tt102938:2:5').positionMs,321987);
 assert(!store.has('ps5_playback_return'));records.clear();
 // A failed writer can retry in the same browser, without duplicate writes.
 ctx.__nuvioSavePlaybackReturn();pending=boot();
 const writer=pending.PlayerController.flushProgress;let attempts=0;
 pending.PlayerController.flushProgress=async(...args)=>{
  if(++attempts===1)throw new Error('temporary writer failure');
  return writer(...args);
 };
 await pending.restorePs5PlaybackProgress();assert.equal(records.size,0);
 assert(store.has('ps5_playback_return'));
 await pending.restorePs5PlaybackProgress();await pending.restorePs5PlaybackProgress();
 assert.equal(attempts,2);assert.equal(records.size,1);records.clear();
 // Re-entrant boot decisions share one import instead of overwriting a later update.
 status=200;report={positionMs:121234,durationMs:0};ctx.__nuvioSavePlaybackReturn();pending=boot();
 await pending.restorePs5PlaybackProgress();records.clear();await pending.restorePs5PlaybackProgress();
 assert.equal(records.size,0);
})().catch(e=>{console.error(e);process.exit(1)});
"""
        subprocess.run(['node', '-e', script, str(APP/'ps5-resume.js'),
                        str(APP/'ps5-playback-progress.js'), str(APP/'ps5-next.js')], check=True, timeout=10)

    def test_native_progress_sends_trakt_stop_scrobble_on_return(self):
        import subprocess
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const resume=fs.readFileSync(process.argv[1],'utf8');
const progress=fs.readFileSync(process.argv[2],'utf8');
const next=fs.readFileSync(process.argv[3],'utf8');
const store=new Map([['profiles',[{id:'7'},{id:'2'}]]]);
let active='7',traktEnabled=true,flushResult=true,scrobbleThrows=false;
let playbackContext={itemId:'tt102938',itemType:'series',imdbId:'tt102938',videoId:'tt102938:2:5',
 season:2,episode:5,title:'Show',episodeTitle:'Episode five'};
let screenScrobble={contentId:'tt102938',videoId:'tt102938:2:5',contentType:'series',imdbId:'tt102938',
 tmdbId:42,title:'Show',year:2024,seasonNumber:2,episodeNumber:5,episodeTitle:'Episode five',isLive:false};
let report={positionMs:3060000,durationMs:3600000};
const scrobbles=[],flushes=[];
const boot=()=>{
 const ctx={__NUVIO_PS5__:true,URLSearchParams,AbortController,setTimeout,clearTimeout,encodeURIComponent,
 window:{location:{search:'?nuvioPlaybackReturn=1'}},console,
 LocalStore:{get:(k,d)=>store.has(k)?structuredClone(store.get(k)):d,
  set:(k,v)=>store.set(k,structuredClone(v)),remove:k=>store.delete(k)},
 ProfileManager:{getActiveProfileId:()=>active},
 Router:{current:'player',getCurrentScreen:()=>({
  buildDetailRouteParamsFromPlayer:()=>({itemId:playbackContext.itemId,itemType:playbackContext.itemType}),
  buildScrobbleContext:()=>screenScrobble
 }),isWebOsResumeRouteRestorable:()=>false},
 PlayerSettingsStore:{get:()=>({autoplayNextEpisode:true})},
 PlayerController:{createProgressContext:()=>structuredClone(playbackContext),
  flushProgress:async(pos,dur)=>{flushes.push({pos,dur});return flushResult;}},
 TraktScrobbleService:{isEnabled:()=>traktEnabled,stop:async c=>{
  if(scrobbleThrows)throw new Error('trakt offline');
  scrobbles.push(c);
 }},
 fetch:async url=>{
  assert.equal(new URL(url,'http://fixture.invalid').searchParams.get('session'),store.get('ps5_native_progress').session);
  return {status:200,ok:true,json:async()=>report};
 }};
 vm.createContext(ctx);vm.runInContext(resume+'\n'+progress+'\n'+next,ctx);return ctx;
};
(async()=>{
 // Series return sends one Trakt stop scrobble with reported timing and percentage.
 boot().__nuvioSavePlaybackReturn();
 await boot().restorePs5PlaybackProgress();
 assert.equal(scrobbles.length,1);
 assert.equal(scrobbles[0].imdbId,'tt102938');
 assert.equal(scrobbles[0].tmdbId,42);
 assert.equal(scrobbles[0].seasonNumber,2);
 assert.equal(scrobbles[0].episodeNumber,5);
 assert.equal(scrobbles[0].year,2024);
 assert.equal(scrobbles[0].progressPercent,85);
 assert(!store.has('ps5_native_progress'));
 // Placeholder/rejected flush does not scrobble to Trakt.
 scrobbles.length=0;flushResult=false;
 boot().__nuvioSavePlaybackReturn();await boot().restorePs5PlaybackProgress();
 assert.equal(scrobbles.length,0);flushResult=true;
 // Live playback and unknown duration do not scrobble to Trakt.
 screenScrobble={...screenScrobble,isLive:true};
 boot().__nuvioSavePlaybackReturn();await boot().restorePs5PlaybackProgress();
 assert.equal(scrobbles.length,0);
 screenScrobble={...screenScrobble,isLive:false};report={positionMs:600000,durationMs:0};
 boot().__nuvioSavePlaybackReturn();await boot().restorePs5PlaybackProgress();
 assert.equal(scrobbles.length,0);
 // Trakt network error does not block clearing pending return state.
 report={positionMs:1800000,durationMs:3600000};scrobbleThrows=true;
 boot().__nuvioSavePlaybackReturn();await boot().restorePs5PlaybackProgress();
 assert(!store.has('ps5_native_progress'));
 // Profile switch while flushProgress yields cancels Trakt scrobble.
 scrobbleThrows=false;boot().__nuvioSavePlaybackReturn();
 const switched=boot();
 switched.PlayerController.flushProgress=async()=>{active='2';return true;};
 await switched.restorePs5PlaybackProgress();
 assert.equal(scrobbles.length,0);
})().catch(e=>{console.error(e);process.exit(1)});
"""
        subprocess.run(['node', '-e', script, str(APP/'ps5-resume.js'),
                        str(APP/'ps5-playback-progress.js'), str(APP/'ps5-next.js')], check=True, timeout=10)

    def test_native_progress_ignores_scrub_preview_before_stop(self):
        import polish
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'src').mkdir()
            (root/'include').mkdir()
            (root/'core/src/services').mkdir(parents=True)
            (root/'evo/services').mkdir(parents=True)
            (root/'evo/services/PlaybackController.hpp').write_text('')
            (root/'src/evo_webui.c').write_text('''
static char s_h_return[2048];
static void serve_evo(int fd, const char *path)
{
        s_h_start = seconds;
            s_play_start = s_h_start;
    *start = s_play_start;
    if (s_state != P_PLAYING) return;
}
static void *accept_thread(void *arg) {
    while (!s_srv_stop) {
        int c = accept(s_listen_fd, NULL, NULL);
    }
}
''')
            (root/'include/evo_webui.h').write_text('''
void evo_webui_playback_ended(int played);
#if 0
static inline void evo_webui_playback_ended(int played) { (void)played; }
#endif
''')
            (root/'core/src/Application.cpp').write_text('''
void frame(PlaybackController *pb) {
            double pos = pb->getPositionSeconds();
}
''')
            (root/'core/src/services/PlaybackController.cpp').write_text('''#include "evo/services/PlaybackController.hpp"
void PlaybackController::stopPlayback() {
    if (isActive()) {
        saveResumePosition();
    }
}
''')
            polish.patch_playback_progress(root)
            # Execute the adapted frame and stop paths against the actual report
            # endpoint. A scrub-aware getter has the same preview semantics as EVO.
            bridge = (root/'src/evo_webui.c').read_text().split('static void serve_evo')[0]
            source = r'''
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <cerrno>
#include <fcntl.h>
#include <unistd.h>
#include <time.h>
#include <pthread.h>
using std::isfinite;
static pthread_mutex_t s_mx=PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t s_store_mx=PTHREAD_MUTEX_INITIALIZER;
static char s_store_path[512];
static char body[256],status[32];
static int query_param(const char *,const char *,char *out,size_t cap) {
 snprintf(out,cap,"session-37");return 1;
}
static void respond(int,const char *s,const char *,const char *b,size_t n) {
 snprintf(status,sizeof status,"%s",s);memcpy(body,b,n);body[n]=0;
}
static void tlog(const char *,...) {}
static struct { int frames; } g_web_rep;
#define EVO_LOGI(...) ((void)0)
''' + bridge + r'''
class PlaybackController {
public:
 bool scrubbing=false;
 double position=890,target=950;
 bool isActive() const {return true;}
 bool isScrubbing() const {return scrubbing;}
 double getPositionSeconds() const {return scrubbing?target:position;}
 double getDurationSeconds() const {return 1000;}
 void saveResumePosition() {}
 void stopPlayback();
};
''' + (root/'core/src/Application.cpp').read_text() + '\n' + (
                root/'core/src/services/PlaybackController.cpp').read_text() + r'''
int main() {
 snprintf(s_progress_session,sizeof s_progress_session,"session-37");
 PlaybackController pb;
 frame(&pb);
 pb.scrubbing=true;
 frame(&pb); // Preview crosses 90%, but no seek has committed.
 pb.stopPlayback(); // Circle before the automatic scrub commit.
 s_progress_finished=1;
 playback_progress_serve(0,"/evo/progress?session=session-37");
 assert(!strcmp(status,"200 OK"));
 assert(!strcmp(body,"{\"positionMs\":890000,\"durationMs\":1000000}"));
 // A real later position, including a completed seek, must still save on stop.
 s_progress_finished=0;pb.scrubbing=false;pb.position=920;
 pb.stopPlayback();s_progress_finished=1;
 playback_progress_serve(0,"/evo/progress?session=session-37");
 assert(!strcmp(body,"{\"positionMs\":920000,\"durationMs\":1000000}"));
 // A committed seek to zero must not report the stale near-end sample.
 s_progress_finished=0;pb.position=0;pb.stopPlayback();s_progress_finished=1;
 playback_progress_serve(0,"/evo/progress?session=session-37");
 assert(!strcmp(status,"204 No Content"));
 // Teardown's zero duration must not erase an otherwise valid position.
 s_progress_finished=0;pb.position=450;frame(&pb);
 evo_webui_progress_sample(0,0);s_progress_finished=1;
 playback_progress_serve(0,"/evo/progress?session=session-37");
 assert(!strcmp(body,"{\"positionMs\":450000,\"durationMs\":1000000}"));
 s_progress_next_episode=2;
 playback_progress_serve(0,"/evo/progress?session=session-37");
 assert(!strcmp(body,"{\"positionMs\":450000,\"durationMs\":1000000,\"nextEpisode\":2}"));
 evo_webui_return_to_nuvio();
 playback_progress_serve(0,"/evo/progress?session=session-37");
 assert(!strcmp(body,"{\"positionMs\":450000,\"durationMs\":1000000,\"returnToDetail\":true}"));
 // Back navigation must work even if no usable time sample was produced.
 s_progress_position=0;
 playback_progress_serve(0,"/evo/progress?session=session-37");
 assert(!strcmp(status,"200 OK"));
 assert(!strcmp(body,"{\"positionMs\":0,\"durationMs\":1000000,\"returnToDetail\":true}"));
 // Ready-frame played flag must not be dropped into 204 when position is 0.
 s_progress_return_detail=0;s_progress_next_episode=0;s_progress_played=1;
 playback_progress_serve(0,"/evo/progress?session=session-37");
 assert(!strcmp(status,"200 OK"));
 assert(!strcmp(body,"{\"positionMs\":0,\"durationMs\":1000000,\"played\":true}"));
}
'''
            probe = root/'progress.cpp'
            probe.write_text(source)
            binary = root/'progress'
            subprocess.run(['c++', '-std=c++17', '-pthread', '-I'+str(root),
                            '-I'+str(root/'include'), str(probe), '-o', str(binary)],
                           check=True, timeout=30)
            subprocess.run([str(binary)], check=True, timeout=10)

    def test_native_progress_checkpoints_survive_restart_and_torn_writes(self):
        import json
        import subprocess
        source = r'''
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <cerrno>
#include <string>
#include <fcntl.h>
#include <unistd.h>
#include <time.h>
#include <pthread.h>
using std::isfinite;
static pthread_mutex_t s_mx=PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t s_store_mx=PTHREAD_MUTEX_INITIALIZER;
static char s_store_path[512]="/data/nuvio/state.json";
static std::string root;
static uint64_t now_ms=1000;
static bool tear_write=false;
static std::string mapped(const char *path) {
 assert(!strncmp(path,"/data/nuvio/",12));return root+"/"+(path+12);
}
static int checkpoint_open(const char *path,int flags,int mode) {
 assert(flags&O_SYNC);return open(mapped(path).c_str(),flags,mode);
}
static FILE *checkpoint_fopen(const char *path,const char *mode) {
 return fopen(mapped(path).c_str(),mode);
}
static ssize_t checkpoint_write(int fd,const void *data,size_t size) {
 return write(fd,data,tear_write?size/2:size);
}
static int checkpoint_clock(clockid_t,struct timespec *value) {
 value->tv_sec=now_ms/1000;value->tv_nsec=(now_ms%1000)*1000000;return 0;
}
static int query_param(const char *path,const char *,char *out,size_t cap) {
 snprintf(out,cap,"%s",strchr(path,'=')+1);return 1;
}
static void respond(int,const char *status,const char *,const char *body,size_t size) {
 printf("%s\n%.*s\n",status,(int)size,body);
}
static void tlog(const char *,...) {}
#define open checkpoint_open
#define fopen checkpoint_fopen
#define write checkpoint_write
#define clock_gettime checkpoint_clock
''' + (APP/'ps5-playback-progress.c').read_text() + r'''
int main(int argc,char **argv) {
 assert(argc==3);root=argv[1];std::string mode=argv[2];
 if(mode=="read"||mode=="wrong") {
  playback_progress_serve(0,mode=="read"?"/evo/progress?session=session-37":
                         "/evo/progress?session=wrong-session");
  return 0;
 }
 snprintf(s_progress_session,sizeof s_progress_session,"session-37");
 evo_webui_return_to_nuvio(); // Explicit navigation also must not survive a crash.
 s_progress_next_episode=2; // A crash must not persist automatic launch intent.
 evo_webui_progress_sample(61.25,mode=="unknown"?0:200);
 playback_progress_checkpoint(); // First measured position is durable promptly.
 if(mode=="unknown")return 0;
 evo_webui_progress_sample(92.5,200);now_ms=30999;
 playback_progress_checkpoint(); // 29.999 seconds, not due yet.
 if(mode=="before")return 0;
 now_ms=31000;tear_write=mode=="failed";
 playback_progress_checkpoint(); // Exactly 30 seconds.
 if(mode=="failed") {
  now_ms=61000;playback_progress_checkpoint(); // Never tear the surviving slot.
  return 0;
 }
 if(mode=="after")return 0;
 evo_webui_progress_sample(mode=="zero"?0:42.125,200);
 if(mode=="zero")now_ms=61000;
 else {now_ms=32000;s_progress_finished=1;++s_progress_revision;}
 playback_progress_checkpoint(); // Backward seek / final sample, not maximum position.
}
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            probe, binary = root/'checkpoint.cpp', root/'checkpoint'
            probe.write_text(source)
            subprocess.run(['c++', '-std=c++17', '-pthread', str(probe), '-o', str(binary)],
                           check=True, timeout=30)
            def run(path, mode):
                output = subprocess.check_output([str(binary), str(path), mode], text=True, timeout=10)
                status, _, body = output.partition('\n')
                return status, json.loads(body) if body.strip() else None
            for mode, expected in [('before', 61250), ('after', 92500), ('failed', 61250),
                                   ('final', 42125), ('zero', 0), ('unknown', 61250)]:
                data = root/mode
                data.mkdir()
                run(data, mode)
                # A separate process has no surviving native session or samples.
                report = run(data, 'read')
                if expected:
                    self.assertEqual(report, ('200 OK', {'positionMs': expected,
                                     'durationMs': 0 if mode == 'unknown' else 200000}))
                else:
                    self.assertEqual(report, ('204 No Content', None))
                self.assertEqual(run(data, 'wrong'), ('404 Not Found', None))
            # A damaged latest checkpoint falls back to the preceding complete one.
            newest = root/'after/state.json.progress.0'
            original = newest.read_bytes()
            for damaged in [original[:len(original)//2], original.replace(b'92500', b'92501')]:
                newest.write_bytes(damaged)
                self.assertEqual(run(root/'after', 'read'),
                                 ('200 OK', {'positionMs': 61250, 'durationMs': 200000}))
            unreadable = root/'unreadable'
            unreadable.mkdir()
            self.assertEqual(run(unreadable, 'read'), ('404 Not Found', None))
            for slot in range(2):
                (unreadable/f'state.json.progress.{slot}').mkdir()
            self.assertEqual(run(unreadable, 'read'), ('503 Service Unavailable', None))

    def test_native_hui_prompts_survive_hidden_controls_and_copied_labels(self):
        import polish
        import subprocess
        # Minimal host drawing surface. Exercise the emitted HUD through its
        # public set/draw contract without fetching a GPU library in host CI.
        header = r'''
#include <cassert>
#include <string>
#include <vector>
struct evo_playback_osd_params_t {
 const char *metadata="", *skip_label="";
 int skip_countdown=0, next_episode=0, playback_ended=0, paused=0, scrub_active=0;
 int nuvio_active=1;
};
namespace hui::gfx {
struct Color { float alpha=1; Color with_alpha(float a) const { return {alpha*a}; } };
struct Rect { float x,y,w,h; float cy() const { return y+h/2; } };
struct DrawList {
 float opacity=1; std::vector<std::string> text; std::vector<float> cards;
 void push_opacity(float a) { opacity*=a; } void pop_opacity() { opacity=1; }
 void bordered_rect(Rect,int,Color,int,Color) { cards.push_back(opacity); }
};
}
namespace hui::ui {
struct Fonts { int regular=0,semibold=0; };
enum class Button { r1,l1,circle };
enum class Align { right };
struct Hint { Button button; const char *label; };
struct HintLayout { int size=0,text_size=0,item_gap=0; float cy=0; };
struct GlyphStyle { static int dark() { return 0; } };
inline void text(gfx::DrawList &list,int,const std::string &s,float,float,int,gfx::Color,
                 Align=Align::right) { list.text.push_back(s); }
inline void draw_hints(gfx::DrawList &list,const Fonts &,int,const Hint *h,int n,
                       float,bool,HintLayout) {
 for(int i=0;i<n;++i) list.text.push_back(h[i].label);
}
}
namespace evo::kit {
namespace ui=hui::ui;
using namespace hui::gfx; using hui::ui::Align;
struct Palette { Color accent; };
struct Context { ui::Fonts fonts; Palette palette; };
const Color kInk{},kWhite{}; const float kMargin=60;
class OsdScreen {
public:
 void set(const evo_playback_osd_params_t &p);
 void draw(DrawList &list,const Context &ctx,bool hidden) const;
 bool focus() const;
private:
    void draw_top(hui::gfx::DrawList &list, const Context &ctx) const;
    std::string title_, meta_;
 std::string skip_label_;
 bool skip_on_=false;
 evo_playback_osd_params_t raw_;
 struct { float value=0; } chrome_, skip_;
 void draw_captions(DrawList &,const Context &,float) const {}
 void draw_skip(DrawList &,const Context &) const;
};
}
'''
        source = r'''
#include "evo_hui_osd.hpp"
namespace evo::kit {
void OsdScreen::set(const evo_playback_osd_params_t &p) {
 auto str=[](const char *s){return std::string(s?s:"");};raw_=p;
    meta_ = str(p.metadata);
    skip_on_ = p.skip_label && *p.skip_label;
    if (skip_on_) skip_label_ = p.skip_label;
    raw_.skip_label = nullptr;
}
void OsdScreen::draw_skip(DrawList &,const Context &) const {
    if (skip_.value <= 0.01f || skip_label_.empty())
        return;
}
void OsdScreen::draw_top(DrawList &list, const Context &ctx) const { (void)list;(void)ctx; }
void OsdScreen::draw(DrawList &list,const Context &ctx,bool hidden) const {
 float chrome=hidden?0:1;
 if (!hidden) draw_top(list,ctx);
        draw_captions(list, ctx, chrome);
}
bool OsdScreen::focus() const {
    return chrome_.value > 0.01f || raw_.scrub_active || raw_.paused;
}
}
int main() {
 using namespace evo::kit; Context ctx;OsdScreen osd;evo_playback_osd_params_t p;
 std::string label="Skip recap";p.skip_label=label.c_str();p.skip_countdown=10;osd.set(p);
 label.assign(1000,'x'); // The browser/controller's input strings need not survive set().
 for(bool hidden:{false,true}) {
  DrawList frame;osd.draw(frame,ctx,hidden);assert(osd.focus());
  assert((frame.text==std::vector<std::string>{"Skip recap","Dims in 10s"}));
  assert(frame.cards==std::vector<float>{1});
 }
 p.skip_label="Skip credits";p.skip_countdown=0;p.next_episode=2;osd.set(p);
 DrawList both;osd.draw(both,ctx,true);
 assert((both.text==std::vector<std::string>{"Skip credits","Next episode in 2s","Keep watching","Back to Nuvio"}));
 assert((both.cards==std::vector<float>{0.5f,1}));
 p.skip_label="";p.next_episode=-1;osd.set(p);DrawList manual;osd.draw(manual,ctx,true);
 assert((manual.text==std::vector<std::string>{"Next episode","Play now","Keep watching","Back to Nuvio"}));
 p.next_episode=0;p.playback_ended=1;osd.set(p);DrawList ended;osd.draw(ended,ctx,true);
 assert((ended.text==std::vector<std::string>{"Playback ended","Back to Nuvio"}));
 p.playback_ended=0;osd.set(p);DrawList empty;osd.draw(empty,ctx,true);
 assert(empty.text.empty() && empty.cards.empty() && !osd.focus());
}
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path, text in [('ui_kit/include/evo_hui_osd.hpp', header),
                               ('ui_kit/src/evo_hui_osd.cpp', source)]:
                target = root/path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            polish.patch_playback_hui(root)
            binary = root/'probe'
            subprocess.run(['c++', '-std=c++17', '-Wall', '-Wextra', '-Werror',
                '-I'+str(root/'ui_kit/include'), str(root/'ui_kit/src/evo_hui_osd.cpp'),
                '-o', str(binary)], check=True, timeout=30)
            subprocess.run([str(binary)], check=True, timeout=10)

    def test_native_skip_metadata_endpoint_confines_queries_and_preserves_failures(self):
        import polish
        import shutil
        import subprocess
        compiler = shutil.which('cc')
        if not compiler:self.skipTest('No host C compiler')
        fixture = '#include "evo_webui.h"\nstatic void serve_evo(int fd, const char *path)\n{\n}\n'
        emitted = polish.patch_skip_metadata_proxy(fixture)
        source = r'''
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
static char result_status[64], result_body[1024], result_request[1024];
static int network_status=200;
static void tlog(const char *format,...) { (void)format; }
static int query_param(const char *path,const char *key,char *out,size_t cap) {
 char needle[64];snprintf(needle,sizeof needle,"%s=",key);
 const char *p=strstr(path,needle);out[0]=0;if(!p)return 0;p+=strlen(needle);
 size_t n=strcspn(p,"&");if(n>=cap)n=cap-1;memcpy(out,p,n);out[n]=0;return 1;
}
static void respond(int fd,const char *status,const char *type,const char *body,size_t n) {
 (void)fd;assert(!strcmp(type,"application/json"));
 snprintf(result_status,sizeof result_status,"%s",status);
 assert(n<sizeof result_body);memcpy(result_body,body,n);result_body[n]=0;
}
static int evo_net_http_get_sync(const char *url,const char **h,int count,char **body,size_t *n,int *status) {
 (void)h;(void)count;*status=network_status;
 snprintf(result_request,sizeof result_request,"%s",url);
 *body=strdup(url);*n=strlen(*body);return network_status==200?0:-8;
}
static int evo_net_http_post_sync(const char *url,const char *post,const char **h,int count,char **body,size_t *n,int *status) {
 *status=network_status;
 snprintf(result_request,sizeof result_request,"%s|%s|%s|%s",url,count>0&&h[0]?h[0]:"",count>1&&h[1]?h[1]:"",post?post:"");
 *body=strdup(post?post:"");*n=strlen(*body);return network_status==200?0:-8;
}
''' + emitted + r'''
int main(void) {
 serve_evo(0,"/evo/skip-metadata?imdb_id=tt0108778&season=1&episode=14");
 assert(!strcmp(result_status,"200 OK"));
 assert(!strcmp(result_request,"https://api.introdb.app/segments?imdb_id=tt0108778&season=1&episode=14"));
 serve_evo(0,"/evo/skip-metadata?imdb_id=tt9876&is_movie=true");
 assert(!strcmp(result_status,"200 OK"));
 assert(!strcmp(result_request,"https://api.introdb.app/segments?imdb_id=tt9876&is_movie=true"));
 serve_evo(0,"/evo/skip-metadata?provider=aniskip&mal_id=21&episode=1");
 assert(!strcmp(result_status,"200 OK"));
 assert(!strcmp(result_request,"https://api.aniskip.com/v2/skip-times/21/1?types[]=op&types[]=ed&types[]=recap&types[]=mixed-op&types[]=mixed-ed&episodeLength=0"));
 serve_evo(0,"/evo/skip-metadata?provider=animeskip-shows&anilist_id=16498&client_id=client-1");
 assert(!strcmp(result_status,"200 OK"));
 assert(strstr(result_request,"https://api.anime-skip.com/graphql|Content-Type: application/json|X-Client-ID: client-1|"));
 assert(strstr(result_body,"findShowsByExternalId(service: ANILIST, serviceId: \\\"16498\\\")"));
 serve_evo(0,"/evo/skip-metadata?provider=animeskip-episodes&show_id=01234567-89ab-cdef-0123-456789abcdef&client_id=client-1");
 assert(!strcmp(result_status,"200 OK"));
 assert(strstr(result_body,"findEpisodesByShowId(showId: \\\"01234567-89ab-cdef-0123-456789abcdef\\\")"));
 const char *bad[]={"imdb_id=tt1/evil&season=1&episode=14","imdb_id=tt1&season=1/evil&episode=14",
 "imdb_id=tt1&season=1","imdb_id=tt&is_movie=true","imdb_id=tt1&is_movie=anything",
 "url=https://elsewhere.invalid/","provider=aniskip&mal_id=21/evil&episode=1",
 "provider=animeskip-shows&anilist_id=16498&client_id=bad id",
 "provider=animeskip-episodes&show_id=not-a-uuid&client_id=client-1",
 "provider=elsewhere&mal_id=21&episode=1"};
 for(size_t i=0;i<sizeof bad/sizeof bad[0];i++) {
  char path[256];snprintf(path,sizeof path,"/evo/skip-metadata?%s",bad[i]);serve_evo(0,path);
  assert(!strcmp(result_status,"400 Bad Request"));assert(!strcmp(result_body,"{}"));
 }
 network_status=404;
 serve_evo(0,"/evo/skip-metadata?imdb_id=tt0108778&season=1&episode=14");
 assert(!strcmp(result_status,"502 Bad Gateway"));assert(!strcmp(result_body,"{}"));
}
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ['evo_webui.h', 'evo_net.h']:(root/name).write_text('')
            (root/'probe.c').write_text(source)
            subprocess.run([compiler, '-D_POSIX_C_SOURCE=200809L', '-Wall', '-Wextra', '-Werror',
                str(root/'probe.c'), '-o', str(root/'probe')], check=True)
            subprocess.run([str(root/'probe')], check=True)

    def test_ps5_skip_lookup_uses_native_proxy_for_known_providers(self):
        import json
        import os
        import tarfile
        import polish
        pin = next(p for p in json.loads((Path(__file__).resolve().parents[1]/'deps.lock').read_text())['artifacts']
                   if p['id'] == 'nuvio-tv-source')
        archive = Path(os.environ.get('NUVIO_CACHE_DIR', Path(__file__).resolve().parents[1]/'.cache'))/pin['cache_file']
        if not archive.exists():
            self.skipTest('Pinned Nuvio archive not cached; no network fetch')
        with tempfile.TemporaryDirectory() as directory:
            with tarfile.open(archive) as handle:
                handle.extractall(directory, filter='data')
            nuvio = Path(directory)/pin['directory']
            polish.patch_nuvio(nuvio)
            source = (nuvio/'js/data/repository/skipIntroRepository.js').read_text()
            script = r'''
const assert=require('node:assert/strict');
const vm=require('node:vm');
const source=require('node:fs').readFileSync(process.argv[1],'utf8')
  .replace(/^import .*;$/gm,'').replace(/export /g,'');
const calls=[];
const context=vm.createContext({
  URL, AbortController, __NUVIO_PS5__:true,
  Platform:{isTv:()=>false},
  hasVidaaRuntime:()=>false,
  withRequestTimeout:(fn)=>fn(null),
  fetch:async(url, options)=>{calls.push({url, method:options.method, headers:options.headers, body:options.body});
    return {ok:true, json:async()=>({ok:true})};}
});
vm.runInContext(source+'\nthis.fetchJson=fetchJson;', context);
(async()=>{
  await context.fetchJson('https://api.introdb.app/segments?imdb_id=tt1&season=1&episode=2');
  await context.fetchJson('https://api.aniskip.com/v2/skip-times/21/1?types[]=op&episodeLength=0');
  await context.fetchJson('https://api.anime-skip.com/graphql', {
    method:'POST',
    headers:{'Content-Type':'application/json','X-Client-ID':'client-1'},
    body:JSON.stringify({query:'{ findShowsByExternalId(service: ANILIST, serviceId: "16498") { id } }'})
  });
  await context.fetchJson('https://api.anime-skip.com/graphql', {
    method:'POST',
    headers:{'Content-Type':'application/json','X-Client-ID':'client-1'},
    body:JSON.stringify({query:'{ findEpisodesByShowId(showId: "01234567-89ab-cdef-0123-456789abcdef") { season number } }'})
  });
  await context.fetchJson('https://elsewhere.invalid/segments');
  assert.equal(calls[0].url,'/evo/skip-metadata?imdb_id=tt1&season=1&episode=2');
  assert.equal(calls[0].method,'GET');
  assert.equal(calls[1].url,'/evo/skip-metadata?provider=aniskip&mal_id=21&episode=1');
  assert.equal(calls[2].url,'/evo/skip-metadata?provider=animeskip-shows&anilist_id=16498&client_id=client-1');
  assert.equal(calls[2].method,'GET');
  assert.equal(calls[2].body, undefined);
  assert.equal(calls[3].url,'/evo/skip-metadata?provider=animeskip-episodes&show_id=01234567-89ab-cdef-0123-456789abcdef&client_id=client-1');
  assert.equal(calls[4].url,'https://elsewhere.invalid/segments');
  assert.equal(calls[4].method,'GET');
  context.__NUVIO_PS5__=false;
  calls.length=0;
  await context.fetchJson('https://api.aniskip.com/v2/skip-times/21/1?types[]=op&episodeLength=0');
  assert.equal(calls[0].url,'https://api.aniskip.com/v2/skip-times/21/1?types[]=op&episodeLength=0');
})().catch(error=>{console.error(error); process.exitCode=1;});
'''
            path = Path(directory)/'skip.js'
            path.write_text(source)
            import subprocess
            subprocess.run(['node', '-e', script, str(path)], check=True, timeout=20)

    def test_native_skip_handoff_waits_for_metadata_and_rejects_stale_selection(self):
        import json
        import polish
        import subprocess
        source = '''" function go(t){if(done)return;done=1;saveNow(1);"
"  fetch('/evo/play?url='+encodeURIComponent(abs)+'&title='+encodeURIComponent(t||'')+"
"   '&return='+encodeURIComponent(good));}"'''
        hook = ''.join(json.loads(line) for line in polish.fix_playback_handoff(source).splitlines())
        script = r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
async function run(mode) {
 let finish,posted=[],saved=0,enabled=mode!=='disabled',profile='profile-7',timedOut;
 const automatic=mode==='manual'?[]:mode.startsWith('other-types')?['recap','outro']:['intro','movie-credits'];
 const intervals=[{type:'intro',startTime:13.25,endTime:87.75},
  {type:'movie-credits',startTime:610,endTime:690},
  {type:'post-credits',startTime:641.5,endTime:670},
  {type:'recap',startTime:0,endTime:10},{type:'intro',startTime:-1,endTime:7},
  {type:mode==='other-types-ed'?'ed':mode==='other-types-mixed'?'mixed-ed':'outro',startTime:550,endTime:590}];
 const params={itemId:'tt1234',videoId:'tt1234:2:3'};
 const ctx={__NUVIO_PS5__:true,NUVIO:true,done:0,good:'http://fixture.invalid/',
  location:{href:'http://fixture.invalid/'},abs:'https://fixture.invalid/video',
  URL,encodeURIComponent,clearTimeout(){},setTimeout(fn){timedOut=fn;return 1;},
  Router:{current:'player',currentParams:params,getCurrentScreen:()=>({
   buildPlaybackIdentityContext:()=>({itemType:mode==='series'?'tvshow':'movie',
    imdbId:'tt1234',season:2,episode:3})})},
  ProfileManager:{getActiveProfileId:()=>profile},
  PlayerSettingsStore:{get:()=>({skipIntroEnabled:enabled,autoSkipSegmentTypes:automatic})},
  skipIntroRepository:{getMovieSkipIntervals:({imdbId})=>{
    assert.equal(imdbId,'tt1234');return new Promise(resolve=>finish=resolve);},
   getSkipIntervals:(id,s,e)=>{assert.deepEqual([id,s,e],['tt1234',2,3]);
    return new Promise(resolve=>finish=resolve);}},
  getSkipIntervalTargetSeconds:(interval,all)=>{
   assert.strictEqual(all,intervals);return interval.type==='movie-credits'?641.5:interval.endTime;},
  saveNow:()=>saved++,fetch:url=>posted.push(url)};
 ctx.window=ctx;
 vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],'utf8')+'\n'+process.argv[2],ctx);
 ctx.go('Fixture');ctx.go('Duplicate');
 assert.equal(posted.length,0,'No native handoff before metadata settles');
 if(mode==='route')ctx.Router.current='home';
 if(mode==='selection')ctx.Router.currentParams={...params,itemId:'tt9876'};
 if(mode==='profile')profile='profile-9';
 if(mode==='turned-off')enabled=false;
 if(mode==='timeout')timedOut();else if(finish)finish(mode==='missing'?[]:intervals);
 await new Promise(setImmediate);
 if(['route','selection','profile'].includes(mode)) {
  assert.equal(posted.length,0);assert.equal(saved,0);return;
 }
 assert.equal(posted.length,1);assert.equal(saved,1);
 const skip=new URL(posted[0],ctx.good).searchParams.get('skip');
 const expected=mode==='manual'?'i,13.250,87.750;c,610.000,641.500;r,0.000,10.000;c,550.000,590.000;':
  mode.startsWith('other-types')?'i,13.250,87.750;c,610.000,641.500;R,0.000,10.000;C,550.000,590.000;':
  'I,13.250,87.750;C,610.000,641.500;r,0.000,10.000;c,550.000,590.000;';
 assert.equal(skip,['disabled','turned-off','missing','timeout'].includes(mode)?'':expected);
}
(async()=>{for(const mode of ['movie','series','manual','other-types','other-types-ed','other-types-mixed',
 'disabled','turned-off','missing','timeout','route','selection','profile'])
 await run(mode);})().catch(e=>{console.error(e);process.exitCode=1;});
'''
        subprocess.run(['node', '-e', script, str(APP/'ps5-skip.js'), hook], check=True, timeout=10)

    def test_native_manual_skip_boundaries_targets_and_retry(self):
        import subprocess
        source = r'''
#include <assert.h>
#include <errno.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static int query_param(const char *path,const char *key,char *out,size_t cap) {
 (void)key;snprintf(out,cap,"%s",path);return 1;
}
''' + (APP/'ps5-skip.c').read_text() + r'''
static void handoff(const char *wire) {
 playback_skip_parse(wire);memcpy(s_play_skip,s_h_skip,sizeof s_play_skip);
 memcpy(s_skip,s_play_skip,sizeof s_skip);s_skip_suppressed=-1;s_skip_retry_after=0;
 evo_webui_skip_countdown(0,0,0);
}
int main(void) {
 double target=-1;
 handoff("i,13.250,87.750;c,610.000,641.500;");
 assert(!evo_webui_skip_interval(13.249,720,0,0,&target));
 assert(evo_webui_skip_interval(13.25,720,0,0,&target)==1 && target==87.75);
 assert(evo_webui_skip_interval(87.249,720,0,0,&target)==1);
 assert(!evo_webui_skip_interval(87.25,720,0,0,&target));
 assert(evo_webui_skip_interval(620,720,0,0,&target)==2 && target==641.5);
 assert(!evo_webui_skip_interval(650,720,0,0,&target)); /* Preserve the scene. */
 assert(!evo_webui_skip_interval(620,630,0,0,&target)); /* Different cut. */
 assert(!evo_webui_skip_interval(20,0,0,0,&target));
 assert(!evo_webui_skip_interval(NAN,720,0,0,&target));
 /* Merely showing a prompt does not consume it or initiate a seek. */
 for(int n=0;n<10;n++)assert(evo_webui_skip_interval(20,720,n,0,&target)==1);
 assert(evo_webui_skip_interval(20,720,100,1,&target)==1 && target==87.75);
 assert(!evo_webui_skip_interval(20,720,5099,0,&target));
 assert(evo_webui_skip_interval(20,720,5100,0,&target)==1); /* Failed seek can retry. */
 /* The first ten visible playing seconds stay bright. Pausing freezes time. */
 assert(evo_webui_skip_countdown(87.75,1000,1)==10);
 assert(evo_webui_skip_countdown(87.75,1999,1)==10);
 assert(evo_webui_skip_countdown(87.75,2000,1)==9);
 assert(evo_webui_skip_countdown(87.75,3000,0)==8);
 assert(evo_webui_skip_countdown(87.75,33000,0)==8);
 assert(evo_webui_skip_countdown(87.75,33000,1)==8);
 assert(evo_webui_skip_countdown(87.75,40999,1)==1);
 assert(evo_webui_skip_countdown(87.75,41000,1)==0);
 assert(evo_webui_skip_countdown(87.75,50000,1)==0);
 /* Expiry only dims: the interval still accepts a manual skip afterward. */
 assert(evo_webui_skip_interval(20,720,50000,0,&target)==1 && target==87.75);
 assert(evo_webui_skip_interval(20,720,50000,1,&target)==1 && target==87.75);
 assert(evo_webui_skip_countdown(641.5,51000,1)==10); /* New interval. */
 assert(evo_webui_skip_countdown(0,52000,0)==0);
 assert(evo_webui_skip_countdown(641.5,53000,1)==10); /* Reappearing prompt. */
 handoff("c,610,641.5;");
 assert(evo_webui_skip_countdown(641.5,99000,1)==10); /* Same target, new title. */
 for(int n=0;n<8;n++) {
  const char *bad[]={"", "i,-2,7;", "i,2,2;", "i,2,nan;", "i,2,8", "x,2,8;",
   "i,2,8;c,9,inf;", "i,2,8;i,9,10;i,11,12;i,13,14;i,15,16;"};
  handoff(bad[n]);assert(!evo_webui_skip_interval(3,720,0,0,&target));
 }
 handoff("c,610,641.5;");
 assert(!evo_webui_skip_interval(20,720,0,0,&target)); /* No prior-title intro. */
 assert(evo_webui_skip_interval(620,720,0,0,&target)==2);
 /* Each interval's setting decides automation, not its shared credits label. */
 handoff("I,13.25,87.75;c,610,641.5;R,0,10;");
 assert(evo_webui_skip_interval(13.25,720,1000,2,&target)==1 && target==87.75);
 assert(!evo_webui_skip_interval(13.25,720,5999,2,&target));
 assert(evo_webui_skip_interval(13.25,720,6000,2,&target)==1); /* Failed seek retry. */
 assert(!evo_webui_skip_interval(620,720,6001,2,&target)); /* Manual credits. */
 assert(evo_webui_skip_interval(620,720,6002,0,&target)==2);
 assert(evo_webui_skip_interval(620,720,6003,1,&target)==2 && target==641.5);
 assert(evo_webui_skip_interval(2,720,6004,2,&target)==3 && target==10);
 handoff("C,610,641.5;r,0,10;");
 assert(!evo_webui_skip_interval(2,720,0,2,&target)); /* Manual recap. */
 assert(evo_webui_skip_interval(2,720,1,1,&target)==3 && target==10);
 assert(evo_webui_skip_interval(620,720,2,2,&target)==2 && target==641.5);
 assert(!evo_webui_skip_interval(650,720,3,2,&target)); /* Post-credit scene. */
 handoff("i,0,10;I,0,20;");
 assert(!evo_webui_skip_interval(2,720,0,2,&target)); /* First matching interval owns the action. */
 handoff("i,13.25,87.75;");
 assert(!evo_webui_skip_interval(20,720,0,2,&target)); /* New title clears automation. */
 puts("Manual skip timing, scene preservation, validation and retry: PASS");
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)/'skip.c'
            probe.write_text(source)
            binary = Path(tmp)/'skip'
            subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', str(probe),
                            '-lm', '-o', str(binary)], check=True, timeout=30)
            subprocess.run([str(binary)], check=True, timeout=10)

    def test_native_next_episode_countdown_cancel_and_thresholds(self):
        import subprocess
        source = r'''
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <pthread.h>
static pthread_mutex_t s_mx = PTHREAD_MUTEX_INITIALIZER;
static int s_progress_next_episode, s_progress_return_detail;
static struct { int type; double start, end; } s_skip[4];
static void query_param(const char *path,const char *key,char *out,size_t cap) {
 (void)key;snprintf(out,cap,"%s",path);
}
''' + (APP/'ps5-next.c').read_text() + r'''
static void handoff(const char *policy) {
 playback_next_parse(policy);s_play_next=s_h_next;playback_next_begin();
 memset(s_skip,0,sizeof s_skip);s_progress_next_episode=s_progress_return_detail=0;
}
static int tick(double position,uint64_t now,int running,int visible,int action) {
 return evo_webui_next_episode(position,1000,now,running,visible,action);
}
int main(void) {
 handoff("1,3,p,0.99");
 assert(tick(989.99,0,1,1,0)==0);
 assert(tick(990,1000,1,1,0)==3);
 assert(tick(991,1999,1,1,0)==3);
 assert(tick(992,2000,1,1,0)==2);
 assert(tick(992,2500,0,1,0)==2);
 assert(tick(992,32500,0,1,0)==2); /* Pause cannot finish countdown. */
 assert(tick(992,32500,1,1,0)==2);
 assert(tick(993,33999,1,1,0)==1);
 assert(!s_progress_next_episode);
 assert(tick(993,34000,1,1,0)==-2 && s_progress_next_episode==2);
 handoff("1,3,p,0.99");
 assert(tick(990,0,1,1,0)==3);
 assert(tick(991,1000,1,1,2)==0); /* Keep watching persists, including EOF. */
 assert(tick(1000,9000,1,1,0)==0 && !s_progress_next_episode);
 handoff("1,3,p,0.99");
 assert(tick(990,0,1,1,0)==3);
 assert(tick(991,1000,1,0,0)==0); /* Buffering / overlay freezes. */
 assert(tick(991,9000,1,1,0)==3);
 assert(tick(980,9500,1,1,0)==0); /* Rewind below trigger resets. */
 assert(tick(990,9900,1,1,0)==3);
 assert(tick(991,12900,0,1,0)==1 && !s_progress_next_episode);
 assert(tick(991,19900,0,1,0)==1);
 assert(tick(991,19900,1,1,0)==-2);
 handoff("0,3,s,120");
 assert(tick(879.99,0,1,1,0)==0);
 assert(tick(880,0,1,1,0)==-1);
 assert(tick(990,10000,1,1,0)==-1 && !s_progress_next_episode);
 assert(tick(990,10000,0,1,1)==-2 && s_progress_next_episode==1);
 handoff("1,0,p,1");
 assert(tick(999.99,0,1,1,0)==0);
 assert(tick(1000,0,1,1,0)==-2);
 handoff("1,3,p,0.99");
 s_skip[0].type=2;s_skip[0].start=900;s_skip[0].end=995;
 assert(tick(899.99,0,1,1,0)==0 && tick(900,0,1,1,0)==3);
 s_skip[0].end=970; /* Thirty-second post-credit scene exceeds 1% threshold. */
 assert(tick(900,1000,1,1,0)==0 && tick(990,2000,1,1,0)==3);
 assert(!evo_webui_next_episode(120,120.999,3000,1,1,0));
 assert(!evo_webui_next_episode(NAN,1000,3000,1,1,0));
 handoff("2,3,p,0.99");
 assert(tick(989.99,1000,1,1,0)==0);
 assert(tick(990,2000,1,1,0)==1060);
 assert(tick(990,3000,0,1,0)==1059); /* Paused wall timer, not autoplay. */
 assert(tick(990,61999,0,1,0)==1001 && !s_progress_next_episode);
 assert(tick(990,62000,0,1,0)==-3 && s_progress_return_detail);
 assert(tick(990,63000,0,1,0)==0);
 handoff("2,0,p,0.99");
 assert(tick(990,1000,1,1,0)==1060);
 assert(tick(990,1001,0,1,1)==-2 && s_progress_next_episode==1);
 assert(tick(990,1002,0,1,0)==-2); /* Continue stays a one-use transition. */
 handoff("2,3,p,0.99");
 assert(tick(990,1000,1,1,0)==1060);
 assert(tick(990,1100,0,1,2)==-3 && s_progress_return_detail && !s_progress_next_episode);
 const char *bad[]={"", "1,3,p,nan", "1,3,p,0.5", "1,3,s,211", "3,3,p,0.99", "1,4,p,1", "1,3,p,1junk"};
 for(unsigned i=0;i<sizeof bad/sizeof bad[0];i++) {
  handoff(bad[i]);assert(tick(1000,99999,1,1,1)==0);
 }
 puts("Next episode countdown, pause, cancellation, thresholds and handoff reset: PASS");
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)/'next.c'
            probe.write_text(source)
            binary = Path(tmp)/'next'
            subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', str(probe),
                            '-lm', '-pthread', '-o', str(binary)], check=True, timeout=30)
            subprocess.run([str(binary)], check=True, timeout=10)

    def test_native_next_episode_profile_and_one_use_return(self):
        import subprocess
        script = r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const store=new Map();let active='7',returning=true,aired=true;
const settings={autoplayNextEpisode:true,nextEpisodeThresholdMode:'PERCENTAGE',nextEpisodeThresholdPercent:99};
const screen={resolveNextEpisodeInfo:()=>({videoId:'series:3:1',hasAired:aired}),
 params:{playerTitle:'Series'},consecutiveAutoPlayCount:2,getCurrentStreamBingeGroup:()=>'provider-group',
 buildStreamRouteParamsFromPlayer:()=>({itemId:'series',videoId:'series:2:24',season:2,episode:24,
 nextEpisodeVideoId:'series:3:1',episodes:[{id:'series:2:24'},{id:'series:3:1'}]})};
const ctx={__NUVIO_PS5__:true,Router:{current:'player',getCurrentScreen:()=>screen},
 LocalStore:{get:(k,d)=>store.get(k)??d},ProfileManager:{getActiveProfileId:()=>active},
 PlayerSettingsStore:{get:()=>settings},canResumePs5Playback:()=>returning,
 normalizeNextEpisodeThresholdMode:x=>x,normalizeThresholdPercent:x=>x,
 normalizeThresholdMinutesBeforeEnd:x=>x,
 shouldEnterStillWatchingPrompt:x=>x.stillWatchingEnabled&&x.consecutiveAutoPlayCount>=x.threshold};
vm.createContext(ctx);vm.runInContext('const PS5_PROGRESS_KEY="progress";'+fs.readFileSync(process.argv[1],'utf8'),ctx);
const next=ctx.__nuvioCaptureNextEpisode();
assert.equal(next.policy,'1,3,p,0.99');assert.equal(next.params.nextEpisodeVideoId,'series:3:1');
assert.equal(next.params.ps5NativeBingeGroup,'provider-group');assert.equal(next.params.resumePositionMs,0);
assert.equal(next.params.streamUrl,undefined);
const saved={session:'session-37',profileId:'7',next};store.set('progress',saved);
assert.equal(ctx.__nuvioPlaybackNextPolicy('session-37'),'1,3,p,0.99');
assert.equal(ctx.__nuvioPlaybackNextPolicy(''), '');assert.equal(ctx.__nuvioPlaybackNextPolicy('other'),'');
settings.stillWatchingEnabled=true;settings.stillWatchingEpisodeThreshold=2;
assert.equal(ctx.__nuvioCaptureNextEpisode().policy,'2,3,p,0.99');
settings.nextEpisodeThresholdMode='MINUTES_BEFORE_END';settings.nextEpisodeThresholdMinutesBeforeEnd=1.5;
settings.nextEpisodeCountdownEnabled=false;
assert.equal(ctx.__nuvioCaptureNextEpisode().policy,'2,0,s,90');
aired=false;assert.equal(ctx.__nuvioCaptureNextEpisode(),null);aired=true;
returning=false;ctx.__nuvioAcceptNextEpisode(saved,2);assert.equal(ctx.__nuvioTakeNextEpisodeRoute(),null);
returning=true;settings.autoplayNextEpisode=false;
ctx.__nuvioAcceptNextEpisode(saved,2);assert.equal(ctx.__nuvioTakeNextEpisodeRoute(),null);
ctx.__nuvioAcceptNextEpisode(saved,1);active='2';assert.equal(ctx.__nuvioTakeNextEpisodeRoute(),null);
active='7';assert.equal(ctx.__nuvioConsumeNextEpisode({ps5NextEpisodeSession:'session-37'}),false);
ctx.__nuvioAcceptNextEpisode(saved,1);const route=ctx.__nuvioTakeNextEpisodeRoute();
assert.equal(route.ps5NextEpisodeUserInitiated,true);assert.equal(route.videoId,'series:2:24');
assert.equal(ctx.__nuvioTakeNextEpisodeRoute(),null);
assert.equal(ctx.__nuvioConsumeNextEpisode({...route,ps5NextEpisodeSession:'other'}),false);
assert.equal(ctx.__nuvioConsumeNextEpisode(route),true);
assert.equal(ctx.__nuvioConsumeNextEpisode({ps5NextEpisodeSession:'session-37'}),false);
console.log('Next episode policy, aired check, profile gate and one-use authorization: PASS');
'''
        subprocess.run(['node', '-e', script, str(APP/'ps5-next.js')], check=True, timeout=10)

    def test_playback_title_resolves_movie_and_series_episode_without_nuvio_pro_fallback(self):
        import polish
        import subprocess
        sample_c = (
            '"function note(){if(!isPlayerUrl(location.href))good=location.href;}"\n'
            '"window.addEventListener(\'hashchange\',note);window.addEventListener(\'popstate\',note);"\n'
            '"[\'pushState\',\'replaceState\'].forEach(function(k){var o=history[k];"\n'
            '" history[k]=function(s){if(s&&typeof s===\'object\'){lastState=s;if(s.route)evoLog(\'route \'+s.route);}var r=o.apply(this,arguments);note();return r;};});"\n'
            '"function nvNoteTitle(){}"\n'
            '"function handoff(u){"\n'
            '" if(NUVIO){var pr=(lastState&&lastState.params)||{},ks=[\'title\',\'name\',\'metaTitle\',\'itemTitle\',\'showTitle\'],t=\'\';"\n'
            '"  for(var q=0;q<ks.length&&!t;q++){if(typeof pr[ks[q]]===\'string\')t=pr[ks[q]];}"\n'
            '/* The stream screen, still in the DOM under the player, has it in text. */\n'
            '"  nvNoteTitle();if(nvTitle)t=nvTitle;"\n'
            '"  go(t||document.title);return 1;}"\n'
        )
        emitted = polish.fix_playback_title(sample_c)
        self.assertIn("lastState.params)||{},ks=['playerTitle'", emitted)
        self.assertIn("ek=['playerEpisodeTitle','episodeTitle','playerSubtitle']", emitted)
        self.assertIn("if(s.route&&s.route!=='stream'&&s.route!=='player')nvTitle='';", emitted)
        self.assertIn("split_lines(title_.c_str())", (APP/'ps5-player-skin-osd.inc').read_text())
        self.assertIn("esc_rml", (APP/'native_skin.py').read_text())
        with self.assertRaises(RuntimeError):
            polish.fix_playback_title('changed upstream')
        script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
let currentParams = {
  playerTitle: 'Friends',
  season: 2,
  episode: 6,
  playerEpisodeTitle: 'The One with the Baby on the Bus'
};
let currentScreen = null;
let domMap = {};
const ctx = {
  __NUVIO_PS5__: true,
  Router: { get currentParams() { return currentParams; }, getCurrentScreen: () => currentScreen },
  document: { querySelector: (sel) => domMap[sel] || null },
  ProfileManager: { getActiveProfileId: () => '1' },
  PlayerSettingsStore: { get: () => ({}) },
  LocalStore: { get: (_k, d) => d }
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
assert.equal(ctx.__nuvioPlaybackTitle(), 'Friends\nS02E06 The One with the Baby on the Bus');
currentParams = { playerTitle: 'The Avengers', playerSubtitle: '2012' };
assert.equal(ctx.__nuvioPlaybackTitle(), 'The Avengers');
currentParams = { playerTitle: 'Untitled', fallbackTitle: 'Dark', season: 1, episode: 3, episodeTitle: 'S01E03 - Past and Present' };
assert.equal(ctx.__nuvioPlaybackTitle(), 'Dark\nS01E03 Past and Present');
currentParams = { playerTitle: 'Nuvio Pro', itemTitle: 'Andor S01E02', season: 1, episode: 2 };
assert.equal(ctx.__nuvioPlaybackTitle(), 'Andor\nS01E02');
currentParams = {};
domMap = {
  '#stream .stream-route-title': { textContent: '  Severance  ' },
  '#stream .stream-route-episode-code': { textContent: ' S02E01 ' },
  '#stream .stream-route-subtitle': { textContent: ' Hello, Ms. Cobel ' }
};
assert.equal(ctx.__nuvioPlaybackTitle(), 'Severance\nS02E01 Hello, Ms. Cobel');
domMap = {};
assert.equal(ctx.__nuvioPlaybackTitle(), '');
console.log('Playback title formatter: PASS');
'''
        subprocess.run(['node', '-e', script, str(APP/'ps5-general.js')], check=True, timeout=10)

    def test_player_settings_return_and_recursive_mkdir(self):
        import shutil
        import subprocess
        import tempfile
        compiler = shutil.which('cc')
        if not compiler:
            self.skipTest('No host C compiler')

        c_code = r'''
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int evo_mkdir_leaf(const char *path) {
    if (mkdir(path, 0777) == 0 || errno == EEXIST) return 0;
    return -1;
}

int evo_mkdir(const char *path) {
    if (!path || !*path) return -1;
    char tmp[512];
    size_t len = strlen(path);
    if (len >= sizeof(tmp)) return -1;
    memcpy(tmp, path, len + 1);
    while (len > 1 && tmp[len - 1] == '/') tmp[--len] = '\0';
    for (char *p = tmp + 1; *p; p++) {
        if (*p == '/' && *(p - 1) != '/') {
            *p = '\0';
            evo_mkdir_leaf(tmp);
            *p = '/';
        }
    }
    return evo_mkdir_leaf(tmp);
}

int main(int argc, char **argv) {
    assert(argc == 2);
    char path[512];
    snprintf(path, sizeof path, "%s/deep/parent/chain/webui", argv[1]);
    assert(evo_mkdir(path) == 0);
    struct stat st;
    assert(stat(path, &st) == 0 && S_ISDIR(st.st_mode));
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'mkdir_test.c'
            exe = Path(tmp) / 'mkdir_test'
            src.write_text(c_code)
            subprocess.run([compiler, '-Wall', '-Wextra', '-Werror', str(src), '-o', str(exe)], check=True, timeout=10)
            subprocess.run([str(exe), tmp], check=True, timeout=10)

        node_script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const resumeCode = fs.readFileSync(process.argv[1], 'utf8');
const decisionCode = fs.readFileSync(process.argv[2], 'utf8').replace(
  'if (hasSelectedProfileThisSession) {',
  'if (hasSelectedProfileThisSession || await canResumePs5Playback()) {'
);
const store = new Map();
let active = '2';
const profiles = [{ id: '1' }, { id: '2' }];
store.set('profiles', profiles);
const boot = (search = '', ps5 = true) => {
  const ctx = {
    __NUVIO_PS5__: ps5,
    URLSearchParams,
    window: { location: { search } },
    LocalStore: {
      get: (k, d) => (store.has(k) ? store.get(k) : d),
      set: (k, v) => store.set(k, v),
      remove: (k) => store.delete(k)
    },
    ProfileManager: {
      getActiveProfileId: () => active,
      getProfiles: async () => profiles,
      isRememberLastProfileEnabled: () => false,
      hasEverSelectedProfile: () => true
    },
    ProfileSyncService: { pullProfileLockStates: async () => ({ '2': true }) },
    Router: {
      current: 'settings',
      currentParams: {},
      isWebOsResumeRouteRestorable: (r) => ['detail', 'stream', 'home', 'search', 'settings'].includes(r),
      persistWebOsResumeRoute: (r, p) => store.set('webos_last_resume_route', { route: r, params: p, savedAt: Date.now() })
    },
    console
  };
  vm.createContext(ctx);
  vm.runInContext('let hasSelectedProfileThisSession=false;\n' + resumeCode + '\n' + decisionCode, ctx);
  return ctx;
};
(async () => {
  let ctx = boot();
  ctx.__nuvioSaveSettingsReturn();
  assert.equal(store.has('ps5_playback_return'), true);
  const ret = store.get('ps5_playback_return');
  assert.equal(ret.progressSession, 'settings');
  assert.equal(ret.resume.route, 'settings');
  const returningCtx = boot('?nuvioPlaybackReturn=1');
  const decision = await returningCtx.shouldShowProfileSelection();
  assert.equal(decision.show, false);
  assert.equal(returningCtx.canResumePs5Playback(), true);
  assert.equal(store.has('ps5_playback_return'), false);
})().catch(e => { console.error(e); process.exit(1); });
'''
        subprocess.run(['node', '-e', node_script, str(APP/'ps5-resume.js'),
                        str(APP.parent/'tests/fixtures/app_profile_return.js.txt')], check=True, timeout=10)

        patch = (APP.parent / 'patches/evo.patch').read_text()
        self.assertIn('evo_webui_take_settings_requested()', patch)
        self.assertIn('evo_webui_reopen_from_settings()', patch)
        self.assertIn('evo_mkdir("/data")', patch)
        self.assertIn('evo_mkdir(evo_data_path("webui"))', patch)
        self.assertIn('/evo/close?return=', patch)
