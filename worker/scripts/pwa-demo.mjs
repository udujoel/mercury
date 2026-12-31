/**
 * Reproducible private local demo. Isolated temporary Worker, anonymous
 * synthetic content and silent WAV, no real secrets or scheduled jobs.
 */
import {mkdtemp,cp,writeFile,rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join,resolve} from "node:path";
import {fileURLToPath} from "node:url";
import {randomBytes} from "node:crypto";
import {spawn} from "node:child_process";

const workerDir=resolve(fileURLToPath(new URL("..",import.meta.url)));
const dir=await mkdtemp(join(tmpdir(),"mercury-pwa-demo-"));
const access=randomBytes(32).toString("hex");
const native=randomBytes(32).toString("hex");
const wrangler="wrangler@4.177.0";
const executable=process.platform==="win32"?"npx.cmd":"npx";
const port=Number(process.env.PWA_DEMO_PORT||8789);
if(!Number.isInteger(port)||port<1024||port>65535)throw new Error("PWA_DEMO_PORT must be in 1024–65535");
function run(args){
  return new Promise((resolve,reject)=>{
    const child=spawn(executable,["--yes",wrangler,...args],{cwd:dir,stdio:"inherit",env:{...process.env,WRANGLER_SEND_METRICS:"false"}});
    child.once("error",reject);
    child.once("exit",code=>code===0?resolve():reject(new Error("Wrangler exited "+code)));
  });
}
function silentWav(seconds=18,sampleRate=8000){
  const size=seconds*sampleRate*2,b=Buffer.alloc(44+size);
  b.write("RIFF",0);b.writeUInt32LE(36+size,4);b.write("WAVEfmt ",8);
  b.writeUInt32LE(16,16);b.writeUInt16LE(1,20);b.writeUInt16LE(1,22);
  b.writeUInt32LE(sampleRate,24);b.writeUInt32LE(sampleRate*2,28);
  b.writeUInt16LE(2,32);b.writeUInt16LE(16,34);b.write("data",36);b.writeUInt32LE(size,40);
  return b;
}
try{
  await cp(join(workerDir,"src"),join(dir,"src"),{recursive:true});
  await cp(join(workerDir,"pwa"),join(dir,"pwa"),{recursive:true});
  await writeFile(join(dir,"wrangler.toml"),`name = "mercury-pwa-demo"
main = "src/index.js"
compatibility_date = "2026-08-01"
[vars]
USER_TIMEZONE = "Europe/Lisbon"
[[r2_buckets]]
binding = "BRIEFINGS"
bucket_name = "mercury-pwa-demo"
[assets]
directory = "./pwa"
binding = "PWA_ASSETS"
run_worker_first = true
html_handling = "none"
not_found_handling = "none"
`);
  await writeFile(join(dir,".dev.vars"),`PWA_ACCESS_CODE=${access}\nMERCURY_API_TOKEN=${native}\n`,{mode:0o600});
  await writeFile(join(dir,"sample.wav"),silentWav());
  for(const id of ["2026-12-31-0530","2026-12-30-0540"]){
    const data={
      briefing_id:id,generated_at:id.slice(0,10)+"T05:30:00Z",duration_ms:18000,
      audio_url:"/briefing/"+id+"/audio",segments:[
        {id:"intro",label:"Good morning",start_ms:0},
        {id:"tech",label:"Technology",start_ms:6000},
        {id:"inbox",label:"Your inbox",start_ms:12000}],
      turns:[
        {speaker:"A",segment:"intro",text:"Welcome to a synthetic Mercury edition. This audio is intentionally silent.",start_ms:0,end_ms:6000},
        {speaker:"B",segment:"tech",text:"Try the chapter controls and see the transcript highlight your position.",start_ms:6000,end_ms:12000},
        {speaker:"A",segment:"inbox",text:"No personal mail, calendar, or briefing content was used in this local demo.",start_ms:12000,end_ms:18000}],
      sources:[{title:"Example source",source_name:"Synthetic demo",url:"https://example.com"}],
    };
    const file=id+".manifest.json";
    await writeFile(join(dir,file),JSON.stringify(data));
    await run(["r2","object","put","mercury-pwa-demo/"+file,"--local","--file",file]);
    await run(["r2","object","put","mercury-pwa-demo/"+id+".wav","--local","--file","sample.wav"]);
  }
  console.log("\nMercury synthetic demo: http://127.0.0.1:"+port+"/app/");
  console.log("Temporary browser access code (local demo only): "+access);
  console.log("The demo uses silent audio. Ctrl+C stops the local server; no real data is loaded.\n");
  const child=spawn(executable,["--yes",wrangler,"dev","--local","--ip","127.0.0.1","--port",String(port)],{cwd:dir,stdio:"inherit",env:{...process.env,WRANGLER_SEND_METRICS:"false"}});
  const stop=()=>child.kill("SIGINT");
  process.once("SIGINT",stop);process.once("SIGTERM",stop);
  await new Promise((resolve,reject)=>{child.once("error",reject);child.once("exit",resolve);});
  process.removeListener("SIGINT",stop);process.removeListener("SIGTERM",stop);
}finally{
  await rm(dir,{recursive:true,force:true});
}
