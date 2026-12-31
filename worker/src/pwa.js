/**
 * Private browser companion. A separate high-entropy access code signs a
 * strictly scoped, expiring cookie. Rotating/removing the code revokes all
 * browser sessions without affecting the native app or generation.
 */
const COOKIE = "__Secure-mercury_pwa";
const SESSION_SECONDS = 30 * 24 * 60 * 60;
const POLICY = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; media-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'";
const SECURITY = {
  "cache-control": "private, no-store",
  "content-security-policy": POLICY,
  "x-content-type-options": "nosniff",
  // same-origin preserves Origin on form POSTs; no URL is disclosed cross-origin.
  "referrer-policy": "same-origin",
  "x-frame-options": "DENY",
  "permissions-policy": "camera=(), microphone=(), geolocation=()",
  "x-robots-tag": "noindex, nofollow",
};
const STATIC = new Set(["/app/app.js", "/app/style.css", "/app/manifest.webmanifest", "/app/sw.js", "/app/login.js", "/app/icon-180.png", "/app/icon-192.png", "/app/icon-512.png"]);
const enc = new TextEncoder();

function secured(response) {
  const headers = new Headers(response.headers);
  for (const [k,v] of Object.entries(SECURITY)) headers.set(k,v);
  return new Response(response.body, { status: response.status, headers });
}
function detail(message, status, headers = {}) {
  return new Response(JSON.stringify({detail: message}), {status, headers: {"content-type":"application/json", ...headers}});
}
function redirect(location, cookie) {
  return new Response(null,{status:303,headers:{location,...(cookie ? {"set-cookie":cookie} : {})}});
}
function configured(env) {
  return typeof env.PWA_ACCESS_CODE === "string" &&
    /^[A-Za-z0-9_-]{43,128}$/.test(env.PWA_ACCESS_CODE) &&
    env.PWA_ACCESS_CODE !== env.MERCURY_API_TOKEN &&
    !!env.PWA_ASSETS;
}
function hex(bytes) {
  return Array.from(new Uint8Array(bytes), x=>x.toString(16).padStart(2,"0")).join("");
}
function unhex(value) {
  return Uint8Array.from(value.match(/../g), x=>parseInt(x,16));
}
async function signingKey(code) {
  return crypto.subtle.importKey("raw",enc.encode(code),{name:"HMAC",hash:"SHA-256"},false,["sign","verify"]);
}
function cookieHeader(value, maxAge) {
  return `${COOKIE}=${value}; Path=/app/; HttpOnly; Secure; SameSite=Strict; Max-Age=${maxAge}`;
}
async function issueSession(code) {
  const expiry = Math.floor(Date.now()/1000)+SESSION_SECONDS;
  const nonce = hex(crypto.getRandomValues(new Uint8Array(16)));
  const data = `v1.${expiry}.${nonce}`;
  const signature = hex(await crypto.subtle.sign("HMAC",await signingKey(code),enc.encode("mercury-pwa:"+data)));
  return cookieHeader(data+"."+signature,SESSION_SECONDS);
}
async function authorized(request, env) {
  const values = (request.headers.get("cookie")||"").split(";").map(x=>x.trim()).filter(x=>x.startsWith(COOKIE+"="));
  if(values.length!==1) return false;
  const value = values[0].slice(COOKIE.length+1);
  const match = /^(v1\.([0-9]{1,12})\.[a-f0-9]{32})\.([a-f0-9]{64})$/.exec(value);
  if (!match) return false;
  const now = Math.floor(Date.now()/1000);
  const expiry=Number(match[2]);
  if(expiry<=now || expiry>now+SESSION_SECONDS) return false;
  return crypto.subtle.verify("HMAC",await signingKey(env.PWA_ACCESS_CODE),unhex(match[3]),enc.encode("mercury-pwa:"+match[1]));
}
async function boundedBody(request) {
  const reader=request.body?.getReader();
  if(!reader) return "";
  const chunks=[]; let size=0;
  try {
    for(;;){
      const {done,value}=await reader.read();
      if(done) break;
      size+=value.byteLength;
      if(size>1024){await reader.cancel();return null;}
      chunks.push(value);
    }
    const bytes=new Uint8Array(size);
    let offset=0;
    for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.byteLength;}
    return new TextDecoder().decode(bytes);
  } finally {reader.releaseLock();}
}
function sameOrigin(request) {
  return request.headers.get("origin")===new URL(request.url).origin;
}
async function validCode(candidate,code) {
  if(typeof candidate!=="string" || !/^[A-Za-z0-9_-]{43,128}$/.test(candidate))return false;
  // Verify a fixed-domain MAC with the configured key rather than comparing
  // a secret string with a prefix-dependent early exit.
  const challenge=enc.encode("mercury-pwa-login");
  const signature=await crypto.subtle.sign("HMAC",await signingKey(candidate),challenge);
  return crypto.subtle.verify("HMAC",await signingKey(code),signature,challenge);
}
function asset(env,path,request) {
  // Never forward browser cookies or auth headers to the asset binding.
  return env.PWA_ASSETS.fetch(new Request(new URL(path,request.url),{method:request.method==="HEAD"?"HEAD":"GET"}));
}

// One byte range only. Ignore unsupported/multipart Range headers (a full
// 200 response is allowed by HTTP); reject a single unsatisfiable range.
function parseRange(raw,size) {
  if(!raw)return null;
  const m=/^bytes=(\d*)-(\d*)$/i.exec(raw.trim());
  if(!m||(!m[1]&&!m[2]))return null;
  if(size===0)return false;
  if(!m[1]){
    const suffix=Number(m[2]);
    if(suffix===0)return false;
    const length=Math.min(suffix,size);
    return {offset:size-length,length};
  }
  const offset=Number(m[1]);
  const end=m[2] ? Number(m[2]) : size-1;
  if(offset>=size || end<offset)return false;
  return {offset,length:Math.min(size-1,end)-offset+1};
}

async function browserAudio(request,env,id) {
  for(const [ext,type] of [["m4a","audio/mp4"],["wav","audio/wav"]]){
    const key=id+"."+ext;
    const head=await env.BRIEFINGS.head(key);
    if(!head)continue;
    const headers={"content-type":type,"accept-ranges":"bytes",etag:head.httpEtag};
    if(request.method==="HEAD"){
      return new Response(null,{headers:{...headers,"content-length":String(head.size)}});
    }
    // If-Range is only honored for a matching strong ETag. Date/weak
    // validators conservatively get the full current representation.
    const validator=request.headers.get("if-range");
    const range=(!validator || validator===head.httpEtag) ?
      parseRange(request.headers.get("range"),head.size):null;
    if(range===false)return new Response(null,{status:416,headers:{...headers,"content-range":`bytes */${head.size}`}});
    // Protect range metadata from a simultaneous regeneration. R2 returns
    // a bodyless object on precondition failure; retry on the next request.
    const obj=await env.BRIEFINGS.get(key,{
      onlyIf:{etagMatches:head.etag},
      ...(range?{range}:{}),
    });
    if(!obj || !("body" in obj))return detail("Briefing audio changed. Please retry.",503,{"retry-after":"1"});
    if(range){
      const {offset,length}=obj.range??range;
      if(offset!==range.offset||length!==range.length)return detail("Audio range changed. Please retry.",503);
      return new Response(obj.body,{status:206,headers:{...headers,
        "content-range":`bytes ${offset}-${offset+length-1}/${head.size}`,
        "content-length":String(length)}});
    }
    return new Response(obj.body,{headers:{...headers,"content-length":String(head.size)}});
  }
  return detail("No audio for this briefing.",404);
}

export async function handlePwa(request,env,read) {
  return secured(await route(request,env,read));
}
async function route(request,env,read) {
  const path=new URL(request.url).pathname;
  const method=request.method;
  if(!configured(env))return detail("Mercury browser companion is not configured.",503);
  if(path==="/app" && method==="GET")return redirect("/app/");
  if(STATIC.has(path) && (method==="GET" || method==="HEAD")){
    return asset(env,path,request);
  }
  if(path==="/app/session" && method==="POST"){
    if(!sameOrigin(request))return detail("Invalid request origin.",403);
    if(!(request.headers.get("content-type")||"").startsWith("application/x-www-form-urlencoded"))return detail("Unsupported request.",415);
    const body=await boundedBody(request);
    if(body===null)return detail("Request too large.",413);
    const form=new URLSearchParams(body);
    const code=form.get("access_code");
    if(form.getAll("access_code").length!==1 || !await validCode(code,env.PWA_ACCESS_CODE)){
      return redirect("/app/?error=1");
    }
    return redirect("/app/",await issueSession(env.PWA_ACCESS_CODE));
  }
  if(path==="/app/logout" && method==="POST"){
    if(!sameOrigin(request))return detail("Invalid request origin.",403);
    return redirect("/app/",cookieHeader("",0));
  }
  const hasSession=await authorized(request,env);
  if(path==="/app/" && method==="GET"){
    return asset(env,hasSession?"/app/player.html":"/app/login.html",request);
  }
  // A bearer token for the native API alone is not a browser session.
  if(!hasSession)return detail("Sign in to Mercury to continue.",401);
  if(path==="/app/api/briefings"&&method==="GET")return read.list(env);
  const match=/^\/app\/api\/briefing\/([^/]+)(?:\/(audio|digest))?$/.exec(path);
  if(match){
    const id=read.decode(match[1]);
    if(!id||!read.valid(id))return detail("Invalid briefing id.",400);
    if(match[2]==="audio"&&(method==="GET"||method==="HEAD"))return browserAudio(request,env,id);
    if(method==="GET"&&match[2]==="digest")return read.digest(request,env,id);
    if(method==="GET"&&!match[2])return read.manifest(request,env,id);
  }
  return detail("Not found.",404);
}
