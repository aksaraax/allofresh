import frida, time
d = frida.get_usb_device()
pkg = "id.allofresh.ecommerce"
try:
    d.kill(pkg)
except Exception:
    pass
pid = d.spawn(pkg, env={"http_proxy": "192.168.18.29:8080", "https_proxy": "192.168.18.29:8080"})
print("spawned", pid)
d.resume(pid)
time.sleep(2)
print("resumed")
