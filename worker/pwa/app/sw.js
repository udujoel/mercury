/* Intentionally network-only. No Cache Storage, no private offline media,
 * no intercept of audio ranges. A failed navigation gets only generic text. */
self.addEventListener("install",()=>self.skipWaiting());
self.addEventListener("activate",event=>event.waitUntil(self.clients.claim()));
self.addEventListener("fetch",event=>{
  const url=new URL(event.request.url);
  if(event.request.mode!=="navigate" || url.origin!==self.location.origin ||
     !url.pathname.startsWith("/app/") || event.request.method!=="GET")return;
  event.respondWith(fetch(event.request).catch(()=>new Response(
    "Mercury is offline. Reconnect to load your private briefing.",
    {status:503,headers:{"content-type":"text/plain;charset=utf-8","cache-control":"no-store"}}
  )));
});
