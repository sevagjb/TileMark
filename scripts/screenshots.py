"""Make every picture of the guide, the README and the website again, with invented links.

    pip install -r requirements.txt pillow playwright && playwright install chromium
    python3 scripts/screenshots.py            # writes docs/images/*.webp
    python3 scripts/screenshots.py /tmp/new   # or somewhere else, to look first

Starts a TileMark of its own with an empty, temporary data folder: it never touches a real one.
Set CHROMIUM to use a browser that is already installed. The version under the name is the
newest one in CHANGELOG.md. Afterwards, look at the pictures before committing them.
"""
import colorsys, io, os, random, re, shutil, sys, tempfile, threading, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "docs", "images")
os.makedirs(OUT, exist_ok=True)
DATA = tempfile.mkdtemp(prefix="tilemark-pictures-")
os.environ.update(DATA_DIR=DATA, TILEMARK_NO_WORKERS="1", NO_PROXY="127.0.0.1,localhost")
sys.path.insert(0, ROOT)
import app as A
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

A.queue = lambda i: None  # nothing is fetched: titles and pictures are made up below
A.APP_VERSION = re.search(r"^## (\d+\.\d+\.\d+)", open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").read(), re.M).group(1)


def keep(name, png):
    Image.open(io.BytesIO(png)).convert("RGB").save(os.path.join(OUT, name + ".webp"), quality=86, method=6)


# ---------------------------------------------------------------- an invented library
c=A.app.test_client(); assert c.post("/api/setup",json={"username":"alex","password":"adminpass1","code":A.setup_code()}).status_code<300
c.post("/api/users",json={"username":"robin","password":"userpass11"})
def G(n,p=None,col=None): return c.post("/api/groups",json={"name":n,"parent_id":p,"color":col}).get_json()["id"]
sh=G("Smart home",None,"#4c8bf5"); lab=G("Home lab",None,"#1f9e8a"); pr=G("3D printing",None,"#e8793a"); rd=G("Reading",None,"#8e6ad8"); rc=G("Recipes",None,"#3fa55a"); tr=G("Travel",None,"#d6589f")
net=G("Network",lab); st=G("Storage",lab); mon=G("Monitoring",lab,"#e0a31b")
HUE={sh:(215,255),lab:(160,200),net:(165,205),st:(150,190),mon:(35,55),pr:(15,40),rd:(255,290),rc:(95,140),tr:(320,355)}
L=[(sh,"https://www.home-assistant.io/docs/","Home Assistant documentation","Guides for automations, scripts and dashboards.","Start here for automations and scripts",1),
(sh,"https://www.shelly.com/","Shelly knowledge base","Guides and API references for Shelly smart relays and plugs.","",0),
(sh,"https://nodered.org/","Node-RED","Low-code programming for event-driven applications.","",0),
(sh,"https://kno.wled.ge/","WLED project","Fast and feature-rich firmware for addressable LED strips.","",0),
(sh,"https://www.zigbee2mqtt.io/","Zigbee2MQTT","Use your Zigbee devices without the vendor's bridge or gateway.","",0),
(sh,"https://esphome.io/","ESPHome","Control your ESP8266/ESP32 by simple yet powerful configuration files.","",0),
(lab,"https://www.proxmox.com/","Proxmox Virtual Environment","Open-source server virtualization management.","",0),
(lab,"https://docs.docker.com/","Docker documentation","How to build, share and run containers.","",0),
(net,"https://www.wireguard.com/","WireGuard","A fast, modern and secure VPN tunnel.","",0),
(net,"https://openwrt.org/","OpenWrt","A Linux operating system for routers.","",0),
(st,"https://www.truenas.com/docs/","TrueNAS documentation","Storage pools, snapshots and shares.","",1),
(st,"https://old-wiki.example.net/raid-guide","RAID guide (old wiki)","","",0),
(mon,"https://grafana.com/","Grafana","Dashboards for everything you measure.","",0),
(pr,"https://www.printables.com/","Printables","Free 3D models and a community of makers.","",1),
(pr,"https://www.thingiverse.com/","Thingiverse","Digital designs for physical objects.","",0),
(pr,"https://help.prusa3d.com/","Print troubleshooting","What a failed print is telling you.","",0),
(pr,"https://ellis3dp.com/Print-Tuning-Guide/","Print tuning guide","Calibrate step by step.","",0),
(rd,"https://www.theverge.com/","The Verge","Technology news and reviews.","",0),(rd,"https://arstechnica.com/","Ars Technica","News and analysis for people who love technology.","",0),
(rd,"https://www.quantamagazine.org/","Quanta Magazine","Illuminating science and mathematics.","",0),(rd,"https://news.ycombinator.com/","Hacker News","","",0),
(rc,"https://www.seriouseats.com/","Serious Eats","Recipes and techniques, tested in the kitchen.","",0),(rc,"https://www.kingarthurbaking.com/","King Arthur Baking","Bread, cakes and everything in between.","",0),
(rc,"https://www.ah.nl/allerhande","Allerhande","Recipes for every day.","Sunday soup list",1),
(tr,"https://www.rome2rio.com/","Rome2Rio","Discover how to get anywhere by plane, train, bus, ferry and car.","",0),(tr,"https://www.seat61.com/","The Man in Seat 61","How to travel by train and ship worldwide.","",0),
(tr,"https://www.ns.nl/","NS - Dutch railways","Plan your train journey in the Netherlands.","",0)]
random.seed(7); now=int(time.time()); ids=[]
for i,(g,u,t,d,n,fav) in enumerate(reversed(L)):
    ids.append((c.post("/api/links",json={"url":u,"group_id":g,"title":t,"note":n}).get_json()["id"],g,t,d,fav,i))
with A.db() as k:
    for lid,g,t,d,fav,i in ids:
        broken="old wiki" in t; nme=None
        if not broken:
            lo,hi=HUE[g]; q=[tuple(int(x*255) for x in colorsys.hls_to_rgb((h%360)/360,l,s)) for h,l,s in((random.uniform(lo-12,lo+8),.5,.62),(random.uniform(hi-8,hi+12),.36,.6))]
            im=Image.new("RGB",(640,360)); dr=ImageDraw.Draw(im)
            for x in range(1000): dr.line((x,0,x-360,360),fill=tuple(int(q[0][z]*(1-x/1000)+q[1][z]*x/1000) for z in range(3)))
            for _ in range(3):
                ov=Image.new("RGBA",im.size); o=ImageDraw.Draw(ov); x,y,r=random.randint(0,640),random.randint(0,360),random.randint(60,150); o.ellipse((x-r,y-r,x+r,y+r),fill=(255,255,255,34)); im.paste(ov,(0,0),ov)
            ov=Image.new("RGBA",im.size); o=ImageDraw.Draw(ov)
            for m in range(2): x=random.randint(230,400); o.rounded_rectangle((x,120+m*60+random.randint(-8,8),x+random.randint(140,200),0+142+m*60),11,fill=(255,255,255,110))
            im.paste(ov,(0,0),ov); nme=f"{lid}-1.webp"; im.save(os.path.join(A.THUMB_DIR,nme))
        k.execute("UPDATE links SET title=?,description=?,status='ok',thumb=?,thumb_kind=?,pinned=?,created_at=?,broken=? WHERE id=?",(t,d,nme or "","image" if nme else "",fav,now-86400*(30-i),int(broken),lid))
r=c.post("/api/links",json={"url":"http://www.esphome.io/","title":"ESPHome","allow_duplicate":True}) 
c.put("/api/prefs",json={"layout":"panel","thumb":"m","theme":"light","style":"classic"})
threading.Thread(target=make_server("127.0.0.1",8098,A.app,threaded=True).serve_forever,daemon=True).start()
U="http://127.0.0.1:8098/"
def prefs(**k): c.put("/api/prefs",json={"layout":"panel","thumb":"m","theme":"light","style":"classic","lang":"en","start":"last",**k})

# ---------------------------------------------------------------- the pictures
with sync_playwright() as pw:
    b=pw.chromium.launch(executable_path=os.environ.get("CHROMIUM") or None)
    ctx=lambda **k:b.new_context(locale="en-GB",timezone_id="Europe/Amsterdam",reduced_motion="reduce",**k)
    cx=ctx(viewport={"width":1280,"height":800},device_scale_factor=1.25); p=cx.new_page(); errs=[]; p.on("pageerror",lambda e:errs.append(str(e)))
    def save(n, pg=None, **k):
        (pg or p).wait_for_timeout(350)
        keep(n, (pg or p).screenshot(**k))
    def go(filter="",opens=(),pg=None,**pr):
        pg=pg or p; prefs(**pr); pg.evaluate("([f,o])=>{localStorage.setItem('tm.filter',f);localStorage.setItem('tm.openSubs',JSON.stringify(o));localStorage.removeItem('tm.openSec')}",[str(filter),list(opens)]); pg.reload(); pg.wait_for_selector("#side .gitem, .section",state="attached"); pg.mouse.move(1279,799); pg.wait_for_timeout(300)
    p.goto(U+"login"); p.wait_for_timeout(300); p.set_viewport_size({"width":528,"height":670}); save("sign-in"); p.set_viewport_size({"width":1280,"height":800})
    ins=p.locator("input:visible"); ins.nth(0).fill("alex"); ins.nth(1).fill("adminpass1"); p.keyboard.press("Enter"); p.wait_for_selector("#side")
    p.route("**/api/mqtt",lambda r:(lambda resp,d:r.fulfill(response=resp,json=d))(*(lambda resp:(resp,patch(resp.json())))(r.fetch())))
    def patch(d):
        d["status"]={"state":"connected","error":"","broker":"192.168.1.10:1883","source":""}; d.update(MQ); return d
    MQ={}
    go(sh,[lab]); save("side-panel")
    p.locator(".card",has_text="Shelly").hover(); p.wait_for_timeout(300); save("card-actions",clip={"x":0,"y":0,"width":1280,"height":367}); p.mouse.move(1279,799)
    go(lab,[lab]); save("subgroups")
    go(sh,[lab]); p.keyboard.press("/"); p.keyboard.type("guide"); save("search"); p.keyboard.press("Escape")
    go(st,[lab]); p.locator(".card",has_text="RAID guide").hover(); p.locator(".card",has_text="RAID guide").locator("button[aria-label=Edit]").click(); save("edit-link"); p.keyboard.press("Escape")
    go("broken",[]); save("broken",clip={"x":0,"y":0,"width":1280,"height":373})
    go("all",[]); p.click("#dupBtn"); save("duplicates"); p.keyboard.press("Escape")
    go("all",[]); p.click("#exportBtn"); save("export"); p.keyboard.press("Escape")
    p.click("#importBtn"); p.fill("#iText","https://www.home-assistant.io/docs/?utm_campaign=x\nhttps://nodered.org/#start\nhttps://www.printables.com\nhttps://www.thingiverse.com/\nhttps://www.thingiverse.com"); save("import"); p.click("#iGo"); p.wait_for_selector("#reviewDlg[open]"); p.wait_for_timeout(4500); save("import-review")
    p.locator("#reviewDlg button",has_text="Discard all").click(); p.wait_for_timeout(300)
    go("",[],start="empty"); save("start-screen"); p.click("#accountBtn"); save("settings"); p.locator("#accountDlg summary",has_text="Two-factor").click(); save("settings-2fa")
    p.locator("#accountDlg summary",has_text="Sync with another").click(); p.check("#syStatus"); p.wait_for_timeout(300); p.locator("#syMake").scroll_into_view_if_needed()
    d=p.locator("#accountDlg").bounding_box(); y=p.locator("#syOff h4").nth(1).bounding_box()["y"]-12; e=p.locator("#syMake").bounding_box(); save("sync-key",clip={"x":d["x"],"y":y,"width":d["width"],"height":e["y"]+e["height"]+16-y})
    c.post("/api/backups/encryption",json={"action":"on","password":"adminpass1","confirm":True})
    go("",[],start="empty"); p.click("#settingsBtn"); p.wait_for_timeout(400); p.locator("#settingsDlg summary",has_text="Restore the whole").click(); p.wait_for_timeout(500)
    d=p.locator("#settingsDlg").bounding_box(); save("backup-encryption",clip={"x":d["x"],"y":d["y"],"width":d["width"],"height":min(d["height"],620)})
    MQ.update(enabled=True,host="192.168.1.10",port=1883,name="TileMark (home lab)"); p.reload(); p.wait_for_timeout(500); p.click("#settingsBtn"); p.wait_for_timeout(300)
    s=p.locator("#settingsDlg summary",has_text="Home Assistant sensors")
    if not p.locator("#mqHost").is_visible(): s.click()
    p.wait_for_timeout(600); save("settings-mqtt")
    # cloud storage as it looks when connected (invented: nothing is contacted)
    for k,who in (("onedrive","alex@example.com"),("google","")):
        A.CLOUDS[k].client_id=A.CLOUDS[k].client_secret="x"
        if who: A.set_setting("cloud_"+k,A.json.dumps({"cid":"1","refresh":"x","account":who,"folder":"links.example.com 3f9a2c","last":now-3600*9,"mark":"","fails":0,"retry":0,"problem":"","login":False}))
    c.post("/api/settings",json={"daily_backup":True})
    p.reload(); p.wait_for_timeout(500); p.click("#settingsBtn"); p.wait_for_timeout(300)
    if not p.locator("#clList").is_visible(): p.locator("#settingsDlg summary",has_text="Connections").click()
    p.wait_for_timeout(600); d=p.locator("#settingsDlg").bounding_box(); save("connections",clip={"x":d["x"],"y":d["y"],"width":d["width"],"height":min(d["height"],620)})
    go("",[],layout="sections",theme="dark",thumb="l"); p.click("#unfoldAll"); p.evaluate("scrollTo(0,0)"); save("sections-dark")
    go(sh,[lab],lang="ar"); save("arabic")
    go(sh,[lab],style="workshop"); save("workshop")
    for l in c.get("/api/state").get_json()["links"]:
        if "www.esphome" in l["url"]: c.delete(f"/api/links/{l['id']}")
    # a view-only copy of another TileMark (invented: nothing is contacted)
    A.set_user_setting(1,"follow",A.json.dumps({"cid":"1","url":"https://links.example.com","name":"alex","tag":"","last":now,"next":now+9**9,"fails":0,"problem":"","key_bad":False,"own":0}))
    go(lab,[lab]); save("follow")
    A.set_user_setting(1,"follow","")
    m=ctx(viewport={"width":390,"height":844},device_scale_factor=2,is_mobile=True,has_touch=True,storage_state=cx.storage_state()).new_page(); m.goto(U); m.wait_for_timeout(300)
    go(sh,[lab],pg=m,style="workshop"); save("phone",m); m.tap("#groupsBtn"); m.wait_for_timeout(400); save("phone-groups",m)
    # what someone else changed in a shared group
    c.post(f"/api/groups/{tr}/shares",json={"username":"robin","can_edit":True}); ro=A.app.test_client(); ro.post("/api/login",json={"username":"robin","password":"userpass11"})
    lid={l["title"]:l["id"] for l in c.get("/api/state").get_json()["links"]}
    ro.post("/api/links",json={"url":"https://www.interrail.eu/","title":"Interrail","group_id":tr}); ro.patch(f"/api/links/{lid['Rome2Rio']}",json={"title":"Route planner","note":"Compare prices first"}); ro.delete(f"/api/links/{lid['NS - Dutch railways']}")
    go(tr,[]); p.locator("#side .gitem.on .edit").click(); p.wait_for_timeout(500); p.click("#gChanges"); p.wait_for_timeout(300); p.mouse.move(1279,799)
    d=p.locator("#changesDlg").bounding_box(); save("shared-changes",clip=d)
    b.close()
shutil.rmtree(DATA, ignore_errors=True)
print(f"Pictures of {A.APP_VERSION} in {OUT}")
if errs: sys.exit("Errors on the page: " + "; ".join(errs))
