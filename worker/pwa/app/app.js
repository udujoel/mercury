"use strict";
const $=id=>document.getElementById(id);
const audio=$("audio"), archive=$("archive"), seek=$("seek");
const progressKey="mercury-pwa-position-v1";
const rates=[1,1.25,1.5,1.75,2,0.75];
let editions=[], selected="", manifest=null, chapters=[], turns=[], generation=0;
let activeTurn=-1, activeChapter=-1, follow=true, dragging=false, signingOut=false;
let lastSaved=0, pendingSeek=null, abort=null, rateIndex=0;
const fmt=s=> {
  s=Math.max(0,Math.floor(Number(s)||0));
  return s>=3600 ? Math.floor(s/3600)+":"+String(Math.floor(s/60)%60).padStart(2,"0")+":"+String(s%60).padStart(2,"0") :
    Math.floor(s/60)+":"+String(s%60).padStart(2,"0");
};
const validId=id=>/^\d{4}-\d{2}-\d{2}(?:-\d{4})?$/.test(id);
const millis=value=>Number.isFinite(value)&&value>=0?value/1000:0;
function element(tag,cls,text){
  const e=document.createElement(tag);
  if(cls)e.className=cls;
  if(text!==undefined)e.textContent=text;
  return e;
}
function editionTitle(id){
  const date=new Date(id.slice(0,10)+"T00:00:00Z");
  if(!Number.isFinite(date.getTime()))return id;
  return new Intl.DateTimeFormat("en",{weekday:"long",month:"long",day:"numeric",timeZone:"UTC"}).format(date);
}
function editionLabel(id){
  return editionTitle(id)+(id.length===15?" · "+id.slice(11,13)+":"+id.slice(13):"");
}
function positions(){
  try {const p=JSON.parse(localStorage.getItem(progressKey)||"{}");
    return p&&typeof p==="object"&&!Array.isArray(p)?p:{};
  }catch{return {};}
}
function saveProgress(force=false){
  if(!selected||!manifest||signingOut || pendingSeek!==null || !Number.isFinite(audio.currentTime))return;
  const now=Date.now();
  if(!force&&now-lastSaved<4000)return;
  lastSaved=now;
  const data=positions();
  const entries=data.episodes&&typeof data.episodes==="object"?data.episodes:{};
  entries[selected]=Math.max(0,audio.currentTime);
  // Only dates and playback positions, never titles, transcripts, audio or credentials.
  const clean=Object.fromEntries(editions.slice(0,100).filter(id=>Number.isFinite(entries[id])).map(id=>[id,entries[id]]));
  try{localStorage.setItem(progressKey,JSON.stringify({last:selected,episodes:clean}));}catch{}
}
function error(message){
  $("error-text").textContent=message;
  $("error").hidden=false;
}
function clearError(){$("error").hidden=true;}
function sessionExpired(){
  signingOut=true;
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  $("layout").hidden=true;
  location.replace("/app/");
}
async function get(path,signal){
  const response=await fetch(path,{credentials:"same-origin",cache:"no-store",signal});
  if(response.status===401){sessionExpired();throw new Error("Session expired.");}
  if(!response.ok)throw new Error("Mercury could not load this briefing ("+response.status+").");
  return response.json();
}
function setNotice(m){
  const notes=[];
  if(Array.isArray(m.degraded_sources)&&m.degraded_sources.length)notes.push("Some sources were unavailable: "+m.degraded_sources.join(", ")+".");
  if(m.narrator_fallback)notes.push("This edition uses the backup narrator voices.");
  $("notice").textContent=notes.join(" ");
  $("notice").hidden=notes.length===0;
}
function validLink(raw){
  try{const u=new URL(raw);return ["https:","http:"].includes(u.protocol)?u.href:null;}catch{return null;}
}
function renderSources(m){
  const list=$("sources");list.replaceChildren();
  const seen=new Set();
  for(const ref of Array.isArray(m.sources)?m.sources:[]){
    if(!ref||typeof ref.title!=="string")continue;
    const key=String(ref.source_name)+"|"+ref.title;
    if(seen.has(key))continue;
    seen.add(key);
    const li=element("li"), link=validLink(ref.url);
    const label=element(link?"a":"span","",ref.title);
    if(link){label.href=link;label.target="_blank";label.rel="noopener noreferrer";}
    li.append(label,element("small","",String(ref.source_name||"Source")));
    list.append(li);
  }
  $("source-wrap").hidden=!list.children.length;
}
function renderChapters(m){
  chapters=(Array.isArray(m.segments)?m.segments:[])
    .filter(c=>c&&typeof c.label==="string"&&Number.isFinite(c.start_ms)&&c.start_ms>=0)
    .sort((a,b)=>a.start_ms-b.start_ms);
  const container=$("chapters");container.replaceChildren();
  activeChapter=-1;
  chapters.forEach((chapter,i)=>{
    const b=element("button","chapter");b.type="button";
    b.append(element("span","num",String(i+1).padStart(2,"0")),element("span","label",chapter.label),
      element("span","stamp",fmt(millis(chapter.start_ms))));
    b.addEventListener("click",()=>jump(millis(chapter.start_ms)));
    container.append(b);
  });
  $("chapter-count").textContent=chapters.length+" sections";
  if(!chapters.length)container.append(element("p","muted","No chapter markers for this edition."));
}
function renderTranscript(m){
  turns=(Array.isArray(m.turns)?m.turns:[]).filter(t=>t&&typeof t.text==="string"&&Number.isFinite(t.start_ms)&&Number.isFinite(t.end_ms)&&t.end_ms>=t.start_ms).sort((a,b)=>a.start_ms-b.start_ms);
  const list=$("transcript");list.replaceChildren();activeTurn=-1;
  list.scrollTop=0;
  turns.forEach(t=>{
    const b=element("button","turn");b.type="button";
    const top=element("div","turn-top");
    top.append(element("span","","HOST "+(t.speaker==="B"?"B":"A")),element("span","",fmt(millis(t.start_ms))));
    b.append(top,element("p","",t.text));
    b.addEventListener("click",()=>jump(millis(t.start_ms)));
    list.append(b);
  });
  if(!turns.length)list.append(element("p","muted","No timed transcript available."));
}
function activeAt(entries,time,checkEnd=false){
  let low=0,high=entries.length-1,found=-1;
  while(low<=high){
    const mid=(low+high)>>1;
    if(millis(entries[mid].start_ms)<=time){found=mid;low=mid+1;}else high=mid-1;
  }
  return checkEnd&&found>=0&&time>=millis(entries[found].end_ms)?-1:found;
}
function renderTime(){
  if(!manifest)return;
  const current=Number.isFinite(audio.currentTime)?audio.currentTime:0;
  const duration=Number.isFinite(audio.duration)&&audio.duration>0?audio.duration:millis(manifest.duration_ms);
  seek.max=String(Math.max(duration,0.1));
  if(!dragging)seek.value=String(Math.min(current,duration));
  seek.setAttribute("aria-valuetext",fmt(current)+" of "+fmt(duration));
  $("elapsed").textContent=fmt(current);
  $("duration").textContent=fmt(duration);
  const chapter=activeAt(chapters,current);
  if(chapter!==activeChapter){
    if(activeChapter>=0)$("chapters").children[activeChapter]?.removeAttribute("aria-current");
    if(chapter>=0)$("chapters").children[chapter]?.setAttribute("aria-current","true");
    $("current-chapter").textContent=chapters[chapter]?.label||"Daily briefing";
    activeChapter=chapter;
  }
  const turn=activeAt(turns,current,true), list=$("transcript");
  if(turn!==activeTurn){
    if(activeTurn>=0)list.children[activeTurn]?.classList.remove("active");
    if(turn>=0){
      const node=list.children[turn];node?.classList.add("active");
      if(follow&&node){
        const offset=node.getBoundingClientRect().top-list.getBoundingClientRect().top+list.scrollTop;
        list.scrollTo({top:Math.max(0,offset-list.clientHeight/3),behavior:"auto"});
      }
    }
    activeTurn=turn;
  }
  if("mediaSession" in navigator&&Number.isFinite(audio.duration)&&audio.duration>0){
    try{navigator.mediaSession.setPositionState({duration:audio.duration,playbackRate:audio.playbackRate,position:Math.min(current,audio.duration)});}catch{}
  }
}
function playState(){
  const playing=!audio.paused&&!audio.ended;
  $("sunset").classList.toggle("playing",playing);
  $("play-icon").hidden=playing;$("pause-icon").hidden=!playing;
  $("play").setAttribute("aria-label",playing?"Pause":"Play");
  $("state").textContent=playing?"Playing":audio.ended?"Finished":"Ready";
  if("mediaSession" in navigator)navigator.mediaSession.playbackState=playing?"playing":"paused";
}
async function togglePlay(){
  if(!manifest)return;
  if(!audio.paused){audio.pause();return;}
  try{await audio.play();clearError();}catch{
    error("Playback could not start. Check your connection or tap Retry.");
  }
}
function jump(value){
  if(!manifest||!Number.isFinite(value))return;
  const duration=Number.isFinite(audio.duration)&&audio.duration>0?audio.duration:millis(manifest.duration_ms);
  const to=Math.min(Math.max(value,0),duration);
  if(audio.readyState===0)pendingSeek=to;
  else {
    try{audio.currentTime=to;}catch{pendingSeek=to;}
  }
  renderTime();saveProgress(true);
}
function mediaSession(){
  if(!("mediaSession" in navigator)||!("MediaMetadata" in window))return;
  navigator.mediaSession.metadata=new MediaMetadata({
    title:"Mercury · "+editionTitle(selected),artist:"Mercury",album:"Daily briefing",
    artwork:[{src:"/app/icon-512.png",sizes:"512x512",type:"image/png"}],
  });
  const actions={play:()=>audio.play().catch(()=>{}),pause:()=>audio.pause(),
    seekbackward:d=>jump(audio.currentTime-(d.seekOffset||15)),
    seekforward:d=>jump(audio.currentTime+(d.seekOffset||30)),
    seekto:d=>jump(d.seekTime),stop:()=>{audio.pause();jump(0);}};
  for(const [action,handler] of Object.entries(actions)){
    try{navigator.mediaSession.setActionHandler(action,handler);}catch{}
  }
}
async function openEdition(id){
  if(!validId(id))return;
  saveProgress(true);
  let token=++generation;
  if(abort)abort.abort();abort=new AbortController();
  audio.pause(); audio.removeAttribute("src");audio.load();
  manifest=null;selected=id;pendingSeek=null;clearError();
  $("notice").hidden=true;$("layout").hidden=true;
  $("edition-title").textContent=editionTitle(id);
  $("episode-meta").textContent="Loading edition…";
  archive.value=id;
  try{
    const m=await get("/app/api/briefing/"+encodeURIComponent(id),abort.signal);
    if(token!==generation)return;
    if(m.briefing_id!==id||!Number.isFinite(m.duration_ms)||m.duration_ms<=0||!Array.isArray(m.turns)||!m.turns.length)
      throw new Error("This edition is not playable. Choose another edition or retry.");
    manifest=m;
    const mins=Math.max(1,Math.round(m.duration_ms/60000));
    $("episode-meta").textContent=mins+" min listening"+(id.length===15?" · "+id.slice(11,13)+":"+id.slice(13):"")+" · Private briefing";
    $("edition-kicker").textContent=id===editions[0]?"LATEST EDITION":"FROM YOUR ARCHIVE";
    setNotice(m);renderChapters(m);renderTranscript(m);renderSources(m);
    const previous=positions().episodes?.[id];
    pendingSeek=Number.isFinite(previous)&&previous>0&&previous<millis(m.duration_ms)-2?previous:0;
    $("resume-note").textContent=pendingSeek>0?"Resume at "+fmt(pendingSeek):"";
    // Never trust manifest-provided audio_url: it could point off-origin.
    audio.src="/app/api/briefing/"+encodeURIComponent(id)+"/audio";
    audio.playbackRate=rates[rateIndex];audio.load();
    $("layout").hidden=false;renderTime();mediaSession();playState();
  }catch(e){
    if(token!==generation||e.name==="AbortError"||signingOut)return;
    $("episode-meta").textContent="Unable to load edition";
    error(e.message||"Unable to load your briefing.");
  }
}
async function initialize(){
  clearError();
  try{
    const payload=await get("/app/api/briefings");
    editions=(Array.isArray(payload.briefings)?payload.briefings:[]).filter(id=>typeof id==="string"&&validId(id));
    archive.replaceChildren();
    if(!editions.length){
      archive.append(element("option","","No editions yet"));archive.disabled=true;
      $("edition-title").textContent="The morning awaits";
      $("episode-meta").textContent="No playable briefings yet. Try again after the next scheduled generation.";
      return;
    }
    for(const id of editions){const opt=element("option","",editionLabel(id));opt.value=id;archive.append(opt);}
    archive.disabled=false;
    const previous=positions().last;
    await openEdition(editions.includes(previous)?previous:editions[0]);
  }catch(e){if(!signingOut){$("episode-meta").textContent="Archive unavailable";error(e.message||"Couldn't load archive.");}}
}
archive.addEventListener("change",()=>openEdition(archive.value));
$("retry").addEventListener("click",()=>selected?openEdition(selected):initialize());
$("play").addEventListener("click",togglePlay);
$("back").addEventListener("click",()=>jump(audio.currentTime-15));
$("forward").addEventListener("click",()=>jump(audio.currentTime+30));
$("restart").addEventListener("click",()=>{jump(0);$("resume-note").textContent="";});
$("rate").addEventListener("click",()=>{
  rateIndex=(rateIndex+1)%rates.length;audio.playbackRate=rates[rateIndex];
  $("rate").textContent=rates[rateIndex]+"×";renderTime();
});
$("follow").addEventListener("click",()=>{
  follow=!follow;$("follow").textContent=follow?"Follow on":"Follow off";
  $("follow").setAttribute("aria-pressed",String(follow));
  if(follow){activeTurn=-1;renderTime();}
});
$("transcript").addEventListener("wheel",()=>{if(follow)$("follow").click();},{passive:true});
$("transcript").addEventListener("touchmove",()=>{if(follow)$("follow").click();},{passive:true});
seek.addEventListener("input",()=>{dragging=true;$("elapsed").textContent=fmt(Number(seek.value));});
seek.addEventListener("change",()=>{dragging=false;jump(Number(seek.value));});
audio.addEventListener("loadedmetadata",()=>{
  if(!manifest)return;
  if(pendingSeek!==null){
    const target=pendingSeek;pendingSeek=null;
    try{audio.currentTime=Math.min(target,Math.max(0,audio.duration-0.1));}catch{}
  }
  renderTime();
});
audio.addEventListener("timeupdate",()=>{renderTime();saveProgress();});
audio.addEventListener("seeked",()=>{renderTime();saveProgress(true);});
audio.addEventListener("play",playState);
audio.addEventListener("pause",()=>{playState();saveProgress(true);});
audio.addEventListener("ended",()=>{playState();saveProgress(true);});
audio.addEventListener("error",async()=>{
  if(!manifest||!audio.getAttribute("src")||signingOut)return;
  const current=generation;
  // Distinguish expired session from ordinary media failure without
  // exposing a session token to JavaScript or logging private data.
  try{await get("/app/api/briefings");}catch{}
  if(!signingOut&&current===generation)error("Audio is unavailable. Reconnect or retry this edition.");
});
$("logout").addEventListener("submit",()=>{
  signingOut=true;audio.pause();
  try{localStorage.removeItem(progressKey);}catch{}
});
window.addEventListener("pagehide",()=>saveProgress(true));
window.addEventListener("pageshow",event=>{if(event.persisted)location.reload();});
document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="hidden")saveProgress(true);});
if(matchMedia("(display-mode: standalone)").matches||navigator.standalone)$("install-hint").hidden=true;
if("serviceWorker" in navigator)navigator.serviceWorker.register("/app/sw.js",{scope:"/app/"}).catch(()=>{});
initialize();
