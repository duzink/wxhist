/* aiorme Service Worker —— 只为「GitHub 打不开时页面还能起」这一件事
   策略：
   - 导航请求：网络优先（no-cache 强制回源验证），6 秒没回来才用缓存页面
     2.5s 太紧：4G 首包 + 600KB 下载常超过 2.5s，会被误判成断网而退回上一版
     缓存页，于是首屏是旧代码旧数据，要手动刷几次才正常。
   - data 目录下所有 json（含子目录）：网络优先（no-cache），2 秒超时回退缓存
   - 同源静态（图标/清单）：缓存优先 + 后台更新
   - 跨域（天气 API）：一律放行，不缓存，数据要实时
   版本号改一次，旧的 shell/data 缓存在 activate 时清掉。

   v2 修两处（2026-12-19）：
   ① install 由 addAll 改为逐个 add。addAll 是原子的，SHELL_FILES 里只要有一个 404
      （实测 manifest.json 就是 404），整份缓存直接落空，离线时导航走 fallback 也 miss，
      最后返回 504 白页——离线壳等于没装。逐个 add 后缺哪个跳哪个。
   ② 原注释写「联网时拿到的永远是最新版」，实际不成立：fetch 默认走 HTTP 缓存，
      Pages 的 max-age=600 意味着最多能旧 10 分钟。导航与 data 请求改为 no-cache，
      强制带 If-None-Match 回源验证，命中 304 时仍用本地副本，不重传 766 KB。 */
var VER   = 'aiorme-2026-12-22-1';
var SHELL = 'shell-' + VER;
var DATA  = 'data-' + VER;
var SHELL_FILES = ['./aiorme.html', './manifest.json', './icon-192.png', './icon-512.png'];

self.addEventListener('install', function(e){
  e.waitUntil(
    caches.open(SHELL)
      .then(function(c){
        return Promise.all(SHELL_FILES.map(function(u){
          /* 单个文件失败（404/503）只跳过它自己，不影响其余文件入缓存 */
          return c.add(u).catch(function(){ return null; });
        }));
      })
      .then(function(){ return self.skipWaiting(); })
  );
});

self.addEventListener('activate', function(e){
  e.waitUntil(
    caches.keys().then(function(keys){
      return Promise.all(keys.map(function(k){
        if(k !== SHELL && k !== DATA) return caches.delete(k);
      }));
    }).then(function(){ return self.clients.claim(); })
  );
});

function delay(ms){
  return new Promise(function(_, rej){ setTimeout(function(){ rej(new Error('timeout')); }, ms); });
}

/* 网络优先：谁先回来用谁，网络失败或超时回退缓存。
   opts 透传给 fetch，导航与数据用 {cache:'no-cache'} 强制回源验证。 */
function netFirst(req, cacheName, ms, fallbackPath, opts){
  return caches.open(cacheName).then(function(c){
    var net = fetch(req, opts || undefined).then(function(res){
      if(res && res.ok){
        /* 数据请求带 ?t= 时间戳，若按原 URL 存，每刷新一次就多一条缓存。
           只按去掉 query 的地址存；match 那边用的是 ignoreSearch，读的时候照样命中。 */
        try{
          var _key = req.url.indexOf('?') >= 0 ? new Request(req.url.split('?')[0]) : req;
          c.put(_key, res.clone());
        }catch(e){}
      }
      return res;
    });
    return Promise.race([net, delay(ms)]).catch(function(){
      return c.match(req, {ignoreSearch: true}).then(function(hit){
        if(hit) return hit;
        if(fallbackPath) return c.match(fallbackPath);
        return new Response('offline', {status: 504, statusText: 'offline'});
      });
    });
  });
}

self.addEventListener('fetch', function(e){
  var req = e.request;
  if(req.method !== 'GET') return;

  var u;
  try{ u = new URL(req.url); }catch(err){ return; }
  if(u.origin !== self.location.origin) return;   /* 天气 API 走浏览器默认，不拦 */

  if(req.mode === 'navigate'){
    e.respondWith(netFirst(req, SHELL, 6000, './aiorme.html', {cache: 'no-cache'}));
    return;
  }

  if(/\/data\/(?:[\w-]+\/)?[\w.-]+\.json$/.test(u.pathname)){
    /* 2 秒太紧：国内到 github.io 常在 3–5 秒，2 秒一到就回退缓存，页面会把
       一份几十小时前的旧档案当成"网络拿到的"，再往下就没有重试机会了。
       5.5 秒仍短于页面 xhrJSON 的 6 秒，回退动作赶在页面放弃之前。 */
    e.respondWith(netFirst(req, DATA, 5500, null, {cache: 'no-cache'}));
    return;
  }

  if(/\.(png|svg|webmanifest|json|css|js)$/.test(u.pathname)){
    e.respondWith(
      caches.open(SHELL).then(function(c){
        return c.match(req, {ignoreSearch: true}).then(function(hit){
          var net = fetch(req).then(function(res){
            if(res && res.ok){ try{ c.put(req, res.clone()); }catch(e){} }
            return res;
          }).catch(function(){ return hit; });
          return hit || net;
        });
      })
    );
  }
});
