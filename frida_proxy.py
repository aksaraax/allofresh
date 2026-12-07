import frida, time, sys

PROXY = "192.168.18.29:8080"
pkg = "id.allofresh.ecommerce"

d = frida.get_usb_device(timeout=10)
try:
    d.kill(pkg)
except Exception:
    pass

pid = d.spawn(pkg)
print("spawned", pid, flush=True)
session = d.attach(pid)

js = r"""
const proxy = '%s';
const keep = {};
const getenv = Module.findExportByName('libc.so', 'getenv');
Interceptor.attach(getenv, {
  onEnter(args) { this.name = args[0].readCString(); },
  onLeave(ret) {
    if (this.name === 'http_proxy' || this.name === 'https_proxy') {
      const k = this.name;
      if (!keep[k]) keep[k] = Memory.allocUtf8String(proxy);
      ret.replace(keep[k]);
    }
  }
});
console.log('getenv hooked');
""" % PROXY

script = session.create_script(js)
script.on('message', lambda m, data: print('MSG', m, flush=True))
script.load()
d.resume(pid)
print("resumed", flush=True)
time.sleep(600)
