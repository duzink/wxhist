#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aiorme 定时采集：和风 / 彩云 / Open-Meteo。
每小时落一条快照到 data/obs/YYYY-MM.jsonl，并刷新 data/latest.json 供前端兜底。"""
import os, re, json, gzip, urllib.request, urllib.parse, datetime, pathlib

# 三种都支持：单条 AIORME_CFG（host|hefeng|caiyun，推荐，只需建一个 secret）、
# 或分开的 QW_HOST / HEFENG_KEY / CAIYUN_TOKEN。
CFG = os.environ.get("AIORME_CFG", "").strip()
if CFG:
    _p = CFG.split("|")
    QW_HOST = _p[0].strip() if len(_p) > 0 else ""
    QW_KEY  = _p[1].strip() if len(_p) > 1 else ""
    CY_TOK  = _p[2].strip() if len(_p) > 2 else ""
    HF_KEY  = _p[3].strip() if len(_p) > 3 else ""
    HF_LOC  = _p[4].strip() if len(_p) > 4 else "106774"
else:
    QW_HOST = os.environ.get("QW_HOST", "").strip()
    QW_KEY  = os.environ.get("HEFENG_KEY", "").strip()
    CY_TOK  = os.environ.get("CAIYUN_TOKEN", "").strip()
    HF_KEY  = os.environ.get("HUAFENG_KEY", "").strip()
    HF_LOC  = os.environ.get("HUAFENG_LOC", "106774").strip()

# 环境变量名兼容（2026-12-27 定案）：workflow 传的是 AIORME_LAT / AIORME_LON /
# AIORME_STATION，而本脚本原先只读 LAT / LON / NMC_STATION，名字对不上，
# 于是三个 secret 从上线起就没生效过，采集一直跑默认的成都坐标与 yGYHR。
# 现在两种名字都认，无前缀优先、有前缀兜底；都空才用默认值。
# collect.py 用的是带前缀那套，这里做兼容后两个脚本的口径才一致。
def _env(*names):
    for n in names:
        v = (os.environ.get(n) or "").strip()
        if v:
            return v
    return ""

CITY = _env("CITY", "AIORME_CITY")  or "成都"
LAT  = _env("LAT",  "AIORME_LAT")   or "30.659"
LON  = _env("LON",  "AIORME_LON")   or "104.066"

ROOT = pathlib.Path(__file__).resolve().parent
OBS  = ROOT / "data" / "obs"
OBS.mkdir(parents=True, exist_ok=True)

UA = {"User-Agent": "aiorme-collector/1.0"}

def get(url, headers=None, timeout=20):
    h = dict(UA); h["Accept-Encoding"] = "identity"
    if headers: h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
    return raw.decode("utf-8", "replace")

def safe(fn):
    try:
        return fn()
    except Exception as e:
        return {"__err": type(e).__name__ + ": " + str(e)[:120]}

def qw(path):
    if not (QW_HOST and QW_KEY):
        raise RuntimeError("QW_HOST / HEFENG_KEY 未配置")
    loc = urllib.parse.quote("%s,%s" % (LON, LAT))
    return json.loads(get("https://%s/v7%s?location=%s" % (QW_HOST, path, loc),
                          {"X-QW-Api-Key": QW_KEY}))

def cy():
    if not CY_TOK:
        raise RuntimeError("CAIYUN_TOKEN 未配置")
    url = "https://api.caiyunapp.com/v2.6/%s/%s,%s/weather.json" % (CY_TOK, LON, LAT)
    return json.loads(get(url))

def om():
    q = ("&current=temperature_2m,relative_humidity_2m,wind_speed_10m,wind_gusts_10m"
         "&wind_speed_unit=kmh&timezone=Asia%2FShanghai")
    return json.loads(get("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s%s"
                          % (LAT, LON, q)))

def num(v):
    try:
        return float(v)
    except Exception:
        return None

def pick_qw(d):
    n = (d or {}).get("now") or {}
    return {"t": num(n.get("temp")), "h": num(n.get("humidity")),
            "w": num(n.get("windSpeed")), "txt": n.get("text")}

def pick_cy(d):
    rt = (((d or {}).get("result") or {}).get("realtime")) or {}
    h = num(rt.get("humidity"))
    return {"t": num(rt.get("temperature")), "h": round(h * 100, 1) if h is not None else None,
            "sky": rt.get("skycon")}

def hf():
    """华风爱科实况：成都 Location Key 106774。返回温度/湿度/天气词。"""
    if not HF_KEY:
        return None
    url = ("https://openapi.weathercn.com/currentconditions/v1/" + HF_LOC
           + ".json?apikey=" + HF_KEY + "&language=zh-cn&metric=true&details=false")
    r = json.loads(get(url))
    cur = r[0] if isinstance(r, list) and r else r
    if not cur:
        return None
    t = ((cur.get("Temperature") or {}).get("Metric") or {}).get("Value")
    return {"t": num(t), "h": num(cur.get("RelativeHumidity")), "txt": cur.get("WeatherText")}


def pick_om(d):
    c = (d or {}).get("current") or {}
    return {"t": c.get("temperature_2m"), "h": c.get("relative_humidity_2m"),
            "w": c.get("wind_speed_10m")}

def met():
    """met.no 参考位：只取 timeseries[0] 的 instant.details。
       met.no 强制要可识别的 User-Agent，UA 里不带联系方式会被 403。
       前端把 met 当风速旁证用，这里一并在档案里备一份，免得手机跨境那一跳抖一下就没数据。"""
    url = ("https://api.met.no/weatherapi/locationforecast/2.0/compact?lat=%s&lon=%s"
           % (LAT, LON))
    j = json.loads(get(url, {"User-Agent": "aiorme-collector/1.0 github.com/duzink/wxhist"}))
    ts = ((j or {}).get("properties") or {}).get("timeseries") or []
    if not ts:
        return None
    d = (((ts[0].get("data") or {}).get("instant") or {}).get("details")) or {}
    t = num(d.get("air_temperature"))
    if t is None:
        return None
    return {"t": t, "h": num(d.get("relative_humidity")),
            "w": num(d.get("wind_speed")), "p": num(d.get("air_pressure_at_sea_level")),
            "at": ts[0].get("time")}

# 中央气象台站网实况。风速单位是 m/s——/rest/weather 的 wind.speed 给一位小数，
# 风速仪分辨率 0.1 m/s，按 km/h 读会小 3.6 倍；前端 SRC_UNITS.nmc.wind='ms' 与此对齐。
# 站码按区县一区一站，改城市时换这一个变量即可：yGYHR=成都、mqsMW=龙泉驿。
NMC_STATION = _env("NMC_STATION", "AIORME_STATION") or "yGYHR"

def nmc():
    """站网实况。该接口用 9999 当缺测哨兵（成都站气压常年就是这个值），
       不滤掉会把 9999 当成真实气压/温度写进档案，后续统计全废。"""
    j = json.loads(get("https://www.nmc.cn/rest/weather?stationid=" + NMC_STATION,
                       {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                                      "Chrome/120.0 Safari/537.36"}))
    real = (((j or {}).get("data") or {}).get("real")) or {}
    w = real.get("weather") or {}
    wd = real.get("wind") or {}

    def ok(v):
        v = num(v)
        return None if (v is None or v >= 9999) else v

    return {"t": ok(w.get("temperature")), "h": ok(w.get("humidity")),
            "w": ok(wd.get("speed")), "dir": wd.get("direct"),
            "p": ok(w.get("airpressure")), "pub": real.get("publish_time")}


# ---------- 站网备用出口：中国天气网 sk_2d ----------
# 2026-12-27：nmc.cn/rest 全线 502（网关在、后端不应答），站网实况断。
# 中国天气网的 sk_2d 与 /rest/weather 同属气象局体系的城市站实测，作为同一源的第二个出口：
# 页面按「站网本体」消费它（计 2.5 票、可定锚），不按「档案回填」处理。
# 两条硬约束：
#   1) 它只认 weather.com.cn 的 Referer，页面在 github.io 上直连必 403 —— 只能在服务端取；
#   2) 风速给的是 km/h，站网给 m/s。这里就换算成 m/s 落盘，页面不必再算，
#      否则前端按 SRC_UNITS.nmc.wind='ms' 读会把风放大 3.6 倍，体感全错。
D1_REF = {"Referer": "https://www.weather.com.cn/"}
D1_CODE_BY_STATION = {"yGYHR": "101270101", "mqsMW": "101270102"}


def d1_code():
    # 站码优先（已知映射），否则按城市名查码
    c = D1_CODE_BY_STATION.get(NMC_STATION)
    if c:
        return c
    raw = get("http://toy1.weather.com.cn/search?cityname="
              + urllib.parse.quote(CITY), D1_REF).strip()
    if raw.startswith("(") and raw.endswith(")"):
        raw = raw[1:-1]
    arr = json.loads(raw)
    if isinstance(arr, list) and arr and isinstance(arr[0], dict):
        ref = str(arr[0].get("ref") or "")
        if "~" in ref:
            return ref.split("~")[0]
    raise ValueError("d1 城市码解析失败")


def _d1_pub(date_s, time_s, now):
    # d1 只给「12月27日(星期日)」和「16:50」，不给年份。
    # 拼成页面需要的 YYYY-MM-DD HH:MM；若拼出来落在未来半天之外，
    # 说明跨年（12-31 采集、页面已到 1-1），回退一年。
    m = re.search(r"(\d{1,2})月(\d{1,2})日", date_s or "")
    hm = re.match(r"(\d{1,2}):(\d{2})", (time_s or "").strip())
    if not m or not hm:
        return now.strftime("%Y-%m-%d %H:%M")
    try:
        dt = now.replace(month=int(m.group(1)), day=int(m.group(2)),
                         hour=int(hm.group(1)), minute=int(hm.group(2)))
    except ValueError:
        return now.strftime("%Y-%m-%d %H:%M")
    if dt > now + datetime.timedelta(hours=6):
        try:
            dt = dt.replace(year=now.year - 1)
        except ValueError:
            pass
    return dt.strftime("%Y-%m-%d %H:%M")


def d1_obs():
    code = d1_code()
    body = get("http://d1.weather.com.cn/sk_2d/%s.html" % code, D1_REF).strip()
    i = body.find("{")
    if i < 0:
        raise ValueError("d1 返回里没有 JSON")
    j = json.loads(body[i:])

    def n(k):
        v = str(j.get(k, "") or "")
        v = v.replace("km/h", "").replace("%", "").strip()
        try:
            return float(v)
        except Exception:
            return None

    wse = n("wse")
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    return {"ts": now.strftime("%Y-%m-%dT%H:%M+08:00"), "src": "d1",
            "code": code, "city": j.get("cityname") or CITY,
            "t": n("temp"), "h": n("SD"),
            "w": (round(wse / 3.6, 2) if wse is not None else None),
            "wUnit": "ms", "wRaw": j.get("wse"),
            "dir": j.get("WD"), "p": n("qy"),
            "rain": n("rain"), "rain24h": n("rain24h"),
            "weather": j.get("weather"),
            "pub": _d1_pub(j.get("date"), j.get("time"), now)}

now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
snap = {
    "ts": now.strftime("%Y-%m-%dT%H:%M+08:00"),
    "city": CITY,
    "qw": safe(lambda: pick_qw(qw("/weather/now"))),
    "cy": safe(lambda: pick_cy(cy())),
    "om": safe(lambda: pick_om(om())),
    "hf": safe(lambda: hf()),
    "met": safe(met),
    "nmc": safe(nmc),
    "qw3d": safe(lambda: qw("/weather/3d")),
    "qw24h": safe(lambda: qw("/weather/24h")),
}

# 站网备用出口单独落一个文件：不混进 latest.json 的 nmc 槽，
# 免得「档案回填」和「站网本体」两套语义在同一个字段里打架。
try:
    d1doc = {"ok": True, "obs": d1_obs()}
except Exception as e:
    d1doc = {"ok": False, "err": type(e).__name__ + ": " + str(e)[:120],
             "ts": now.strftime("%Y-%m-%dT%H:%M+08:00")}
with open(ROOT / "data" / "nmc_sk.json", "w", encoding="utf-8") as f:
    json.dump(d1doc, f, ensure_ascii=False, indent=0)
print("d1:", json.dumps(d1doc, ensure_ascii=False)[:200])

line = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
with open(OBS / (now.strftime("%Y-%m") + ".jsonl"), "a", encoding="utf-8") as f:
    f.write(line + "\n")

with open(ROOT / "data" / "latest.json", "w", encoding="utf-8") as f:
    json.dump(snap, f, ensure_ascii=False, indent=0)

print(line)
