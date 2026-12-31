"use strict";
if(new URLSearchParams(location.search).has("error")) {
  document.getElementById("login-error").hidden=false;
}
if("serviceWorker" in navigator) navigator.serviceWorker.register("/app/sw.js", {scope:"/app/"}).catch(()=>{});
