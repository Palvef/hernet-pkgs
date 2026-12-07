#!/usr/bin/env python3
"""Slow Stream consumers must preserve HTTP responsiveness and bounded memory."""
import socket,threading,subprocess,tempfile,pathlib,time,http.client,os,json

def port():
 with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
for mode in ['guard']:
 with tempfile.TemporaryDirectory(prefix='njs-flow-',dir=os.environ.get('STREAM_GUARD_TMPDIR','/tmp')) as tmp:
  w=pathlib.Path(tmp);w.chmod(0o755);back,front,limited,http_port=[port() for _ in range(4)]
  stop=threading.Event();serv=socket.socket();serv.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);serv.bind(('127.0.0.1',back));serv.listen()
  def produce(c):
   c.settimeout(.5)
   try:
    chunk=b'x'*65536
    for _ in range(4096):
     if stop.is_set():break
     c.sendall(chunk)
   except OSError:pass
   finally:c.close()
  def accept():
   while not stop.is_set():
    try:c,_=serv.accept()
    except OSError:return
    threading.Thread(target=produce,args=(c,),daemon=True).start()
  threading.Thread(target=accept,daemon=True).start()
  (w/'flow.njs').write_text('function filter(s){let left=Number(s.variables.guard_limit)||0;const limited=left>0;s.on("downstreamGuard",(length,last)=>{if(typeof length !== "number") throw new Error("not a byte count");if(limited){const n=Math.min(length,left);left-=n;return n;}});} export default {filter};')
  (w/'nginx.conf').write_text(f'''load_module {os.environ.get('HA_MODULE_DIR','/usr/lib/nginx/ha-modules/active')}/ngx_stream_js_module.so;
user root;worker_processes 1;pid {w}/pid;error_log {w}/error.log notice;
events{{worker_connections 128;}} http{{access_log off;server{{listen 127.0.0.1:{http_port};location /{{return 200 "ok";}}}}}}
stream{{map $server_port $guard_limit {{{limited} 17;default 0;}} js_import flow from {w}/flow.njs;server{{listen 127.0.0.1:{front};js_filter flow.filter;proxy_buffer_size 16k;proxy_pass 127.0.0.1:{back};}} server{{listen 127.0.0.1:{limited};js_filter flow.filter;proxy_pass 127.0.0.1:{back};}}}}
''')
  p=subprocess.Popen(['nginx','-c',str(w/'nginx.conf'),'-g','daemon off;'],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
  client=None
  try:
   for _ in range(100):
    try:client=socket.create_connection(('127.0.0.1',front),.2);break
    except OSError:time.sleep(.03)
   assert client, (w/'error.log').read_text() if (w/'error.log').exists() else p.stderr.read().decode()
   client.settimeout(.5)
   received=[0]
   def consume():
    while not stop.is_set():
     try:
      data=client.recv(16384)
      if not data:break
      received[0]+=len(data)
     except socket.timeout:continue
     except OSError:break
     time.sleep(.002)
   threading.Thread(target=consume,daemon=True).start()
   lat=[];errors=0
   end=time.monotonic()+8
   while time.monotonic()<end:
    start=time.monotonic();c=http.client.HTTPConnection('127.0.0.1',http_port,timeout=1)
    try:c.request('GET','/');c.getresponse().read()
    except OSError:errors+=1
    finally:c.close()
    lat.append(time.monotonic()-start);time.sleep(.05)
   assert received[0]>1048576, ('guard did not forward data',received[0],(w/'error.log').read_text())
   with socket.create_connection(('127.0.0.1',limited),timeout=2) as cap:
    tail=b''
    while True:
     b=cap.recv(65536)
     if not b:break
     tail+=b
    assert tail==b'x'*17, ('inexact quota tail',len(tail))
   assert errors==0, ('HTTP requests failed',errors)
   assert max(lat)<.5, ('worker starved',max(lat))
   worker=int(pathlib.Path(f'/proc/{p.pid}/task/{p.pid}/children').read_text().split()[0])
   rss=int(next(l for l in pathlib.Path(f'/proc/{worker}/status').read_text().splitlines() if l.startswith('VmRSS:')).split()[1])
   assert rss<65536, ('guard retained payload buffers',rss)
   print(json.dumps({'rss_kib':rss,'received':received[0],'mode':mode,'http_errors':errors,'max_http_ms':round(max(lat)*1000,2),'requests':len(lat)}),flush=True)
  finally:
   stop.set()
   if client:client.close()
   serv.close();subprocess.run(['pkill','-KILL','-P',str(p.pid)],stderr=subprocess.DEVNULL)
   p.kill();p.wait(timeout=5)
