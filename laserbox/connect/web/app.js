"use strict";
const $ = id => document.getElementById(id);
const el = (type, text) => { const n = document.createElement(type); n.textContent = text; return n; };
const ctx = $("frame").getContext("2d"), plot = $("path").getContext("2d");
let session, grid, current, lastImage, frozen = false, view = "camera", lastRevision = -1, frameSeq = 0;
let lastSample = 0, messageTimer, projectInfo, job, refreshTimer, tick = 0;
let frameStamp=0, pointEpoch=0, updateSerial=0, nextUpdate;
function announce(text) {
  clearTimeout(messageTimer);
  $("toast").textContent = text; $("toast").hidden = false;
  messageTimer = setTimeout(() => { $("toast").hidden = true; }, 5400);
}
async function query(url, data, ms = 9000) {
  const init = { cache:"no-store", signal:AbortSignal.timeout(ms) };
  if (data !== undefined) {
    init.method="POST"; init.headers={"X-Laserbox-Session":session.session}; init.body=data;
  }
  const r = await fetch(url, init);
  const obj = await r.json();
  if (!r.ok) throw Error(obj.error || "Check the local connection.");
  return obj;
}
function mark(id, text, state="") {
  $(id).textContent = text; $(id).className="pill "+state;
}
function entries(element, pairs) {
  const list = document.createElement("dl");
  for (const [key, value] of pairs) list.append(el("dt",key),el("dd",value ?? "—"));
  element.replaceChildren(list);
}
function panel(name) {
  const previous=view;
  view = name;
  for (const tab of document.querySelectorAll("[data-view]")) {
    const selected = tab.dataset.view === name;
    tab.setAttribute("aria-pressed", String(selected));
    $(tab.dataset.view).hidden = !selected;
  }
  liveView.show(name === "live"); shop.show(name === "shop");
  if(name === "shop"&&!session?.simulated)$("mode-text").textContent="A job sent from here waits for the button on the Laserbox.";
  if (view === "motion") simulate();
  if (view === "job")showPlayer(playerState);
  if (view === "camera") {
    if(previous!=="camera"&&!frozen)cover("Checking the camera","Waiting for a fresh frame.");
    startCamera();
  }
  else { ++frameSeq; clearTimeout(refreshTimer); }
}
function showProject(lb) {
  projectInfo = lb;
  mark("rest", lb.online ? "Paired" : lb.paired ? "App offline" : "Pairing needed", lb.online?"good":"");
  $("profile").textContent = lb.name || "—";
  $("project").textContent = Number.isInteger(lb.shapes) ? lb.shapes + (lb.shapes===1?" shape":" shapes") + (lb.modified?" · Unsaved":"") : "—";
  const layers=lb.layers||[],box=$("layers");
  box.hidden=!layers.length;box.replaceChildren();
  if(layers.length){
    box.append(el("strong","LightBurn layer settings"));
    for(const row of layers){
      const text=["C"+String(row.slot??"?").padStart(2,"0"),row.mode,
        row.enabled?"Enabled":"Off",row.hidden?"Hidden":"",row.speed_mm_s!=null?Number(row.speed_mm_s.toFixed(3))+" mm/s":"Speed unknown",
        row.peak_pct!=null?row.peak_pct+"% max":"Power unknown",row.passes!=null?"×"+row.passes:"",
        row.sub_layers?"Check sublayers":""].filter(Boolean).join(" · ");
      box.append(el("p",text));
    }
    if(layers.some(r=>r.enabled)){
      const msg=el("p","Check inherited layer settings before importing or exporting.");
      msg.className="warning";box.append(msg);
    }
  }
  const usable=layers.filter(row=>row.enabled && !row.sub_layers && row.speed_mm_s>=2 && row.speed_mm_s<=500);
  $("layer-rate").disabled=usable.length!==1;
  $("layer-rate").onclick=()=>{
    if(usable.length!==1)return;
    if(joining){
      $("first-rate").value=Number(usable[0].speed_mm_s.toFixed(3));
      simulate();return;
    }
    $("speed").value=usable[0].speed_mm_s;
    if(Number($("start").value)>=Number($("speed").value))$("start").value=1;
    simulate();
  };
  $("overlay-status").textContent=lb.overlay?.loaded ? lb.overlay.width+" × "+lb.overlay.height+" px" :
    lb.overlay?.loaded===false ? "None loaded" : "Unknown";
  if(session?.simulated){
    mark("rest","Demo");
    $("lb-hint").textContent="Pairing is off in the simulator. Choose Toolpath → Example to preview a design.";
    return;
  }
  const selected=lb.selected && lb.profile_matches===true;
  $("design").disabled = !selected;
  $("design-label").classList.toggle("disabled", !selected);
  $("pair").disabled = !!lb.paired && !lb.reauthorize;
  $("pair").textContent = lb.paired && !lb.reauthorize ? "Pairing saved" : "Pair with LightBurn";
  $("lb-hint").textContent = selected ? "Design imports add shapes to the open LightBurn project." :
    lb.selected ? "Could not confirm a 500 × 300 GRBL workspace. Check the selected profile." :
    lb.online && lb.name==="Laserbox LIVE" ? "Laserbox LIVE is selected. Start in LightBurn sends a real job." :
    lb.online ? "Choose Laserbox LIVE for real jobs, or the Laserbox preview device to import designs from here." :
    lb.paired ? "Open LightBurn to use the paired connection." : "Open LightBurn and pair it under Setup.";
}
let playerState=null, playerTimer=null, playVersion=0, playBusy=false;
function showPlayer(v){
  clearTimeout(playerTimer);
  if(!v?.simulated)return;
  playerState=v;
  const paused=v.state==="held",running=v.state==="running",active=paused||running;
  const available=job&&!job.errors.length&&!job.relative_moves&&job.segment_count===job.segments.length;
  $("play-job").disabled=playBusy||active||!available;
  $("play-frame").disabled=$("play-job").disabled||!job?.powered_bounds;
  $("play-hull").disabled=$("play-frame").disabled;
  $("play-pause").disabled=$("play-cancel").disabled=!active||playBusy;
  $("play-pause").textContent=paused?"Resume preview":"Pause preview";
  $("play-reset").disabled=active||playBusy;
  for(const id of ["jog-left","jog-right","jog-up","jog-down"])$(id).disabled=active||playBusy;
  if(document.activeElement!==$("play-rate")){
    const option=String(v.feed_override);
    if(!Array.from($("play-rate").options).some(o=>o.value===option)){
      const other=$("play-rate").querySelector("[data-other]")||el("option","");
      other.dataset.other="true"; other.textContent=option; $("play-rate").append(other);
    }
    $("play-rate").value=option;
  }
  const labels={idle:"Idle",running:"Playing",held:"Paused",finished:"Preview ended",cancelled:"Cancelled"};
  mark("play-state",(v.kind==="frame"?"Frame · ":v.kind==="hull"?"Rubber band · ":v.kind==="jog"?"Jog · ":"")+labels[v.state],paused?"warn":running?"good":"");
  $("play-track").value=v.progress_pct;
  $("play-pos").textContent="X "+v.x.toFixed(2)+" · Y "+v.y.toFixed(2)+" mm"+(active?" · S"+Number(v.requested_power.toFixed(1))+" requested":"");
  $("play-time").textContent=v.elapsed_s.toFixed(1)+" / "+v.duration_s.toFixed(1)+" s";
  const c=$("cursor").getContext("2d");
  c.clearRect(0,0,1500,900);
  const same=v.revision===null||v.revision===job?.revision;
  if(v.state!=="idle" && same){
    const {scale,x:dx,y:dy}=lab.viewport();
    if(v.kind==="hull")reviewLab.drawHull(c,v.revision);
    if(v.kind==="frame"&&job?.powered_bounds){
      const [x,y,u,w]=job.powered_bounds;
      c.lineWidth=4;c.strokeStyle="#93d7ff";c.setLineDash([12,8]);
      c.strokeRect(dx+x*scale,dy+y*scale,(u-x)*scale,(w-y)*scale);c.setLineDash([]);
    }
    c.beginPath();c.arc(dx+v.x*scale,dy+v.y*scale,11,0,2*Math.PI);
    c.lineWidth=5;c.strokeStyle="#102729";c.fillStyle="#f8ff95";c.fill();c.stroke();
  }else if(active) $("play-pos").textContent="Playing a different preview · #"+v.revision;
  if(!playBusy && running && view==="job" && !document.hidden){
    const id=playVersion;
    playerTimer=setTimeout(async()=>{
      try{
        const update=await query("/api/playback",undefined,2500);
        if(id===playVersion)showPlayer(update);
      }catch{if(id===playVersion)mark("play-state","Connection lost","warn");}
    },110);
  }
}
async function playerAction(action,data={}){
  if(playBusy)return;
  if(["play","frame","jog","reset"].includes(action))reviewLab.clearHull();
  playBusy=true; ++playVersion;clearTimeout(playerTimer);
  try{playerState=await query("/api/playback",JSON.stringify({action,...data}));}
  catch(e){announce(e.message);}
  finally{playBusy=false;showPlayer(playerState);}
}
function initPlayer(){
  for(const [id,action] of [["play-job","play"],["play-frame","frame"]]){
    $(id).onclick=()=>{if(job)playerAction(action,{revision:job.revision});};
  }
  $("play-pause").onclick=()=>playerAction(playerState?.state==="held"?"resume":"pause");
  $("play-cancel").onclick=()=>playerAction("cancel");
  $("play-reset").onclick=()=>playerAction("reset");
  $("play-rate").onchange=()=>playerAction("override",{category:"feed",percent:Number($("play-rate").value)});
  for(const [id,u,v] of [["left",-5,0],["right",5,0],["up",0,-5],["down",0,5]]){
    $("jog-"+id).onclick=()=>{
      if(!playerState)return;
      const x=playerState.x+u,y=playerState.y+v;
      if(x<0||x>500||y<0||y>300)return announce("That would leave the virtual work area.");
      playerAction("jog",{x,y,feed_mm_min:600});
    };
  }
  $("last-preview").onclick=()=>panel("job");
}
function showComparison(p){
  const match=$("match"),scan=$("scan-review"),info=p?.comparison,r=p?.scans;
  match.hidden=!info;scan.hidden=!r?.detected;
  if(info){
    match.classList.toggle("review",!info.same_movements||!info.same_modal_program);
    const msg=info.same_movements?info.movements[0]+" matching moves · same XY, feed, mode and power":
      "Difference at move "+info.first_different_move;
    match.replaceChildren(el("strong",msg),el("p","File and GRBL stream · previews #"+info.revisions.join(" and #")+
      ". "+(info.same_modal_program?"Parsed commands match after removing comments and duplicate program end.":
      "Other words or blocks differ. Review accessories and startup settings.")));
  }
  if(r?.detected){
    scan.replaceChildren(el("strong","Likely "+r.kind+" · "+r.rows+" rows on "+r.axis+" · "+r.direction),
      el("p","Median pitch "+r.pitch_mm.toFixed(4)+" mm · "+r.power_levels+" power levels · "+
        r.power_changes+" transitions. Blank travel "+r.overscan_low_mm.toFixed(2)+" / "+r.overscan_high_mm.toFixed(2)+" mm."));
    for(const w of r.warnings)scan.append(el("p",w));
  }
}
function showObservation(info){
  if(!info || session?.session==="network")return;
  $("recording").hidden=false;
  const running=info.state==="running", empty=info.state==="empty";
  $("record-status").textContent=empty?"No session recorded.":(running?"Recording":"Finished")+
    " · "+info.rows+" entries · "+info.seconds+" s · "+info.warnings+" warnings · "+info.interruptions+" interruptions";
  for(const b of document.querySelectorAll("[data-record]")){
    const command=b.dataset.record;
    b.disabled=command==="begin"?!empty:["finish","mark"].includes(command)?!running:running||empty;
  }
}

function showStatus(s) {
  showObservation(s.observation);
  if(s.instance && session.instance && s.instance!==session.instance){
    location.reload();
    return;
  }
  const a=s.device, v=s.preview;
  lab.receipt(v.last_stream);
  if(job&&v.last_stream?.revision===job.revision&&job.stream_outcome!==v.last_stream.outcome){
    job.stream_outcome=v.last_stream.outcome;
    lab.invalidateReport();
    reviewLab.resetSweep();reviewLab.resetStock();
    updateExport();
  }
  if(s.playback&&!playBusy)showPlayer(s.playback);
  const changed = !current || current.state !== a.state || current.online !== a.online;
  const lidChanged=current?.lidChanges!==undefined && current.lidChanges!==s.stream?.lid?.changes;
  const streamChanged=current?.interruptions!==undefined && (current.interruptions!==s.stream?.interruptions ||
    current.freshStream&&!s.stream?.fresh);
  current = a;
  lastSample = a.sampled_unix || 0;
  mark("link",session?.simulated ? (a.online?"Simulator connected":"Simulator offline") :
    (a.online?"Laserbox connected":"Laserbox offline"), a.online?"good":"warn");
  const names={P_IDLE:"Idle",P_SLEEP:"Sleeping",P_ERROR:"Fault",P_ONLINE_READY_WORK:"Waiting for the button",P_HUNG:"Paused",P_RESET:"Reset",P_FOCUS:"Focus",P_FINISH:"End reported",P_WORKING:"Working state",P_AUTOWORKING:"Working state",OFFLINE:"Offline"};
  mark("state", names[a.state]||a.state, a.state==="P_IDLE"?"good":a.grbl==="Alarm"?"warn":"");
  function temperature(v) { return Number.isFinite(v) ? v.toFixed(1)+" °C" : "—"; }
  $("cpu").textContent=temperature(a.cpu);
  $("water").textContent=temperature(a.water);
  $("head").textContent=a.head==="normal"?"Normal":a.head==="homing"?"Homing":"Unknown";
  $("run-on").textContent=Number.isInteger(a.run_on_seconds)?a.run_on_seconds+" s reported":"Unknown";
  $("purifier").textContent=a.checks?.purifier||"—";
  $("progress").textContent=a.progress!=null ? a.progress+"%" : ["P_IDLE","P_SLEEP"].includes(a.state) ? "No active job":"—";
  const stream=s.stream;
  const lid=stream?.lid;
  a.lidChanges=lid?.changes;
  a.interruptions=stream?.interruptions;
  a.freshStream=!!stream?.fresh;
  a.lidAlert=!!lid?.unresolved_open;
  $("lid-event").textContent=lid?.last_event ?
    "Last lid event · "+lid.last_event+" "+Math.floor(lid.age)+" s ago"+(lid.continuous?"":". Link interrupted.") :
    "No lid event observed";
  $("lid-event").classList.toggle("error",a.lidAlert);
  if(a.lidAlert)mark("state",lid.continuous?"Lid open":"Check lid","warn");
  $("stream").textContent=stream?.fresh && a.online ? "Receiving" : stream?.message || "—";
  $("events").textContent=stream ? stream.heartbeats+" heartbeats · "+(stream.events.length ?
    "Recent events "+stream.events.slice(0,4).map(e=>e.code+" ("+Math.round(e.age)+" s ago)").join(", "):"No recent state events") : "";
  const observed=(stream?.observations || []).filter(row=>row.warning);
  $("faults").hidden=!observed.length;
  $("faults").textContent=observed.map(row=>row.name+" warning received "+Math.floor(row.age)+" s ago").join(" · ");
  const flags=Object.entries(a.checks || {}).filter(([,val])=>val!=="enable").map(([name])=>name);
  $("warning").textContent=!a.online ? a.message : flags.length ?
    "Controller flags: "+flags.join(" and ")+"." : "Readings arrive from the Laserbox.";
  $("receiver").textContent=v.client?"TCP connected":"Waiting";
  if(v.client && v.received>4 && view!=="job") $("receiver").textContent="Receiving preview";
  $("receiver-info").textContent=v.client ? v.polls+" status requests · "+v.received.toLocaleString()+" bytes in progress" : "Waiting for a local GRBL connection.";
  if(v.capture_held)$("receiver-info").textContent+=" · Incoming preview paused in LightBurn.";
  if(v.holds || v.resets)$("receiver-info").textContent+=" · "+v.holds+" holds and "+v.resets+" resets.";
  if (v.controls_rejected) $("receiver-info").textContent+=" · "+v.controls_rejected+" controls rejected (last "+v.last_control+").";
  const feeds=Object.entries(s.camera||{}).filter(([k])=>k.startsWith("client_"));
  $("camera-counts").textContent=feeds.length?"Other camera clients · "+feeds.map(([key,v])=>
    key.slice(7).replace("_"," ")+" "+v.frames+" frames ("+Math.round(v.age)+" s ago)"+
      (v.last_variant?" · last "+v.last_variant+(v.last_height_mm!=null?" at "+v.last_height_mm+" mm":""):"")).join(" · "):
    "No camera requests from other clients observed this session.";
  $("details").textContent=a.online? "Model "+a.variant+" · 2592 × 1944 px":"Waiting for readings.";
  entries($("versions"),[["H3 Linux",a.versions?.master_h3_img],["Laserbox service",a.package],
    ["Motion ST407",a.versions?.motion_st407_app],["Indicator GD330",a.versions?.rgb_gd330_app],
    ["Purifier ST103",a.versions?.device_st103_app],
    ["Laser hours",a.hours?.tube],
    ["Purifier check",a.checks?.purifier],["Drawer check",a.checks?.drawer],["Controller filter flag",a.checks?.filter]]);
  if (changed||lidChanged||streamChanged) {
    ++frameSeq;clearTimeout(refreshTimer);
    cover("Checking the camera","Waiting for a new frame after a state change.");
    if(check) endCheck();
    frozen=false; $("freeze").textContent="Freeze";
    $("flat").disabled=$("thickness").disabled=$("level").disabled=false;
    resetLayout();
    if (view==="camera") startCamera();
    else { lastImage=null; ctx.clearRect(0,0,2592,1944); }
  }
  if (v.revision !== lastRevision) {
    lastRevision=v.revision;
    updateHistory(v.history||[]);
    query("/api/preview").then(result=>{
      if (!result.revision || result.revision===lastRevision) preview(result.revision?result:null);
    }).catch(()=>{lastRevision=-1;});
  }
}
async function update() {
  const serial=++updateSerial;
  clearTimeout(nextUpdate);
  if (!(tick++%2)) query("/api/lightburn").then(showProject).catch(()=>showProject({}));
  try {
    const s=await query("/api/status");
    if(serial!==updateSerial)return;
    showStatus(s);
  }catch{
    if(serial!==updateSerial)return;
    showStatus({device:{online:false,state:"OFFLINE",message:"The dashboard is not running. Start it with: laserbox run"},preview:{revision:0}});
  }
  nextUpdate=setTimeout(update, document.hidden?9000:1700);
}
function cover(title,text) {
  $("cover").hidden=false; $("empty-title").textContent=title; $("empty-text").textContent=text;
  $("frame").hidden=true; $("freeze").disabled=true;
  $("camera-state").textContent="Bed camera";
  $("grid-pos").textContent="Camera paused";
  lastImage=null;frameStamp=0;++pointEpoch;
  $("mark").disabled=true;
  lab.refreshCut();
}
// The desktop projection and raw lens source have distinct URLs and sizes.
let center=[245,145];
function flatSource(){
  const n=$("thickness").valueAsNumber;
  if(!Number.isFinite(n)||n<0||n>21||!$("thickness").validity.valid) return null;
  const variant=$("level").checked?"editor-balanced/":"editor/";
  return session.camera.replace("snapshot.jpg",variant+Math.round(10*n)+"/snapshot.jpg");
}
function resetLayout(){
  lab.abandonCut();
  invalidateInspection();
  center=[245,145];
  $("overlay").checked=false;
  layoutHint();
}
function layoutHint(){
  const flat=$("flat").checked, usable=!!job?.handoff?.fits;
  $("plane").hidden=!flat;
  $("overlay").disabled=!usable;
  if(!usable)$("overlay").checked=false;
  $("center").disabled=!$("overlay").checked;
  $("flat-url").disabled=!flatSource();
  $("plane-info").textContent=$("overlay").checked ?
    "Preview centre from top left · "+center.map(n=>n.toFixed(1)).join(", ")+" mm. "+(frozen?"Click the image to reposition.":"Freeze to reposition.") :
    "Nominal 490 × 290 mm view. "+(usable?"Artwork starts centred as in the stock editor.":"Load a fitting absolute preview to overlay artwork.");
  lab.refreshCut();
}
function paintArtwork(){
  if(!$("overlay").checked || !job?.handoff?.fits)return;
  const [l,t,r,b]=job.powered_bounds;
  const x0=center[0]-(l+r)/2, y0=center[1]-(b+t)/2;
  ctx.save();
  ctx.beginPath();
  for(const [x,y,u,v,s] of job.segments){
    if(!s)continue;
    ctx.moveTo(4*(x0+x),4*(y0+y));ctx.lineTo(4*(x0+u),4*(y0+v));
  }
  ctx.strokeStyle="rgba(0,24,26,.82)";ctx.lineWidth=8;ctx.stroke();
  ctx.strokeStyle="#e5ff69";ctx.lineWidth=3.2;ctx.stroke();
  ctx.restore();
}
function renderImage() {
  lab.refreshCut();
  if (!lastImage) return;
  const flat=$("flat").checked, frame=$("frame");
  $("screen").classList.toggle("flat",flat);
  const w=flat?1960:2592, h=flat?1160:1944;
  if(lastImage.naturalWidth!==w||lastImage.naturalHeight!==h)return;
  if(frame.width!==w){frame.width=w;frame.height=h;}
  ctx.drawImage(lastImage,0,0);
  if(flat && $("glare").checked){
    const image=ctx.getImageData(0,0,w,h), data=image.data;
    let count=0;
    for(let i=0;i<data.length;i+=4){
      if(Math.min(data[i],data[i+1],data[i+2])<243 || Math.max(data[i],data[i+1],data[i+2])<251)continue;
      ++count;
      const stripe=((i/4)%w+Math.floor(i/4/w))%18<9;
      data[i]=255;data[i+1]=stripe?80:186;data[i+2]=stripe?108:155;
    }
    ctx.putImageData(image,0,0);
    $("highlights").textContent=(100*count/(w*h)).toFixed(2)+"% near white";
  } else $("highlights").textContent="";
  if ($("mesh").checked && grid) {
    ctx.beginPath();
    function trace(points) {
      ctx.moveTo(...points[0]); for (const p of points.slice(1)) ctx.lineTo(...p);
    }
    if(flat){
      for(let y=0;y<h;y+=40)trace([[0,y],[w,y]]);
      for(let x=0;x<w;x+=40)trace([[x,0],[x,h]]);
    } else {
      for (const row of grid.points) trace(row);
      for (let i=0;i<50;i++) trace(grid.points.map(row=>row[i]));
    }
    ctx.strokeStyle="rgba(0,35,37,0.6)"; ctx.lineWidth=flat?4:7; ctx.stroke();
    ctx.strokeStyle="rgba(170,242,173,.9)"; ctx.lineWidth=flat?1.6:3.5; ctx.stroke();
  }
  if(flat){lab.paintCut();paintArtwork();}
  if(check) {
    ctx.lineWidth=5;ctx.font="bold 45px system-ui";ctx.fillStyle="#ffef81";ctx.strokeStyle="#ffef81";
    check.points.forEach(([x,y],i)=>{
      ctx.beginPath();ctx.arc(x,y,18,0,Math.PI*2);ctx.stroke();
      ctx.fillText("ABCDEFG"[i],x+24,y-18);
    });
  }
}
function startCamera() {
  const seq = ++frameSeq;
  clearTimeout(refreshTimer);
  if (!session || view!=="camera" || frozen || !current) return;
  if (!current.online) return cover("Laserbox not connected",current.message||"Check its power and its USB or network cable.");
  if (current.lidAlert) return cover("Camera paused","Waiting for a lid-close event.");
  if (current.state!=="P_IDLE") {
    return cover(current.state==="P_SLEEP"?"Laserbox is asleep":"Camera paused",
      "The live view returns when the machine reports idle.");
  }
  if (document.hidden) return;
  const flat=$("flat").checked, source = flat?flatSource():session.camera;
  if(!source)return cover("Check surface height","Use 0–21 mm, in steps of 0.1 mm. This is a preview input only.");
  const img = new Image();
  img.onload=()=>{
    if(seq!==frameSeq || frozen) return;
    if(img.naturalWidth!==(flat?1960:2592)||img.naturalHeight!==(flat?1160:1944)){
      return cover("Unexpected image size","Check the active camera source.");
    }
    lastImage=img;frameStamp=Date.now();++pointEpoch;
    $("mark").disabled=flat;
    $("cover").hidden=true; $("frame").hidden=false;
    $("freeze").disabled=false; $("camera-state").textContent=flat?"Stock view · 1960 × 1160":"Live · 2592 × 1944";
    if ($("grid-pos").textContent==="Camera paused") $("grid-pos").textContent="Click a point to inspect its grid position.";
    renderImage();
    refreshTimer=setTimeout(startCamera,730);
  };
  img.onerror=()=>{
    if (seq!==frameSeq) return;
    cover("Waiting for a fresh image",
      "The camera did not return a valid frame. Retrying shortly.");
    refreshTimer=setTimeout(startCamera,3500);
  };
  refreshTimer=setTimeout(()=>{
    if(seq!==frameSeq||frozen)return;
    ++frameSeq;
    cover("Camera delayed","Waiting for a fresh image.");
    refreshTimer=setTimeout(startCamera,1000);
  },6500);
  img.src=source+"?t="+Date.now();
}
function drawPath() {
  const p=plot, {scale,x:dx,y:dy}=lab.viewport();
  lab.paintHeat();
  p.fillStyle="#0a1e20"; p.fillRect(0,0,1500,900);
  p.fillStyle="#122c2d";p.fillRect(dx,dy,500*scale,300*scale);
  for(let i=0;i<=500;i+=10) {
    p.strokeStyle=i%50===0?"#416061":"#244143";
    p.lineWidth=i%50===0?2:1; p.beginPath();
    p.moveTo(dx+i*scale,dy);p.lineTo(dx+i*scale,dy+300*scale);
    if(i<=300){p.moveTo(dx,dy+i*scale);p.lineTo(dx+500*scale,dy+i*scale);}
    p.stroke();
  }
  if (!job) {
    p.fillStyle="#d4e3dd";p.font="36px system-ui";p.textAlign="center";
    p.fillText("Choose a G-code file to inspect the path",750,464);return;
  }
  for(const travel of [true,false]) {
    if (travel && !$("travel").checked) continue;
    p.setLineDash(travel?[12,10]:[]);p.lineWidth=travel?2.5:4;
    for(const [x,y,u,v,s] of job.segments) {
      if (travel!==(s===0)) continue;
      p.strokeStyle=travel?"#b3d2db":"hsl("+Math.round(161-Math.min(s,1000)*.103)+" 85% 68%)";
      p.beginPath(); p.moveTo(dx+x*scale,dy+y*scale);p.lineTo(dx+u*scale,dy+v*scale);p.stroke();
    }
  }
  p.setLineDash([]);
}
function updateHistory(records){
  $("history-bar").hidden=!records.length;
  $("history").replaceChildren();
  for(const r of records){
    const opt=el("option",new Date(r.time*1000).toLocaleTimeString()+" · "+r.source+" · "+r.segments+" moves");
    opt.value=String(r.revision);$("history").append(opt);
  }
}
function updateExport(){
  const complete=job?.source!=="GRBL preview"||["captured","played"].includes(job?.stream_outcome);
  $("svg").hidden=!(complete&&job?.program_end&&!job.errors.length&&!job.relative_moves&&job.powered_mm>0&&job.segments.length===job.segment_count);
  if(job)$("svg").href="/preview.svg?revision="+job.revision;
}
function preview(result) {
  const changed=result?.revision!==job?.revision;
  job=result;
  if(changed){lab.jobChanged();reviewLab.jobChanged();}
  drawPath();showComparison(job);showPlayer(playerState);
  $("last-preview").hidden=!job;
  if(job)$("last-preview").textContent="Review "+job.segment_count+" moves · "+job.source;
  if(changed){
    resetLayout();renderImage();
  }
  const hand=job?.handoff;
  $("transfer").hidden=!hand;
  updateExport();
  if(hand){
    $("dimensions").textContent=Number(hand.width.toFixed(3))+" × "+Number(hand.height.toFixed(3))+" mm marked. "+
      (hand.fits?"The stock editor recentres this geometry on a 490 × 290 mm canvas.":"This exceeds the original Laserbox app’s 490 × 290 mm canvas.");
    $("on-bed").disabled=!hand.fits;
    $("compare-line").disabled=!hand.sample;
    $("compare-pair").hidden=!hand.straight_pair;
    const r=job.review;
    $("route-review").textContent=r?r.contours+" marked contours · "+r.marked_segments+" strokes. "+
      (r.route?"Between contours, a different order could reduce travel from "+r.route.travel_mm.toFixed(1)+
        " to "+r.route.candidate_mm.toFixed(1)+" mm. No path was edited.":r.route_reason):"";
  }
  $("metrics").hidden=!job; $("clear").disabled=!job;
  $("notes").replaceChildren();
  $("job-source").textContent=job ? job.source+" · "+job.lines.toLocaleString()+" lines" : "Load a G-code file or choose the example.";
  if (!job) return;
  $("metrics").replaceChildren();
  for(const [label,value] of [["Path length",job.distance_mm.toFixed(1)+" mm"],["Powered path",job.powered_mm.toFixed(1)+" mm"],["Peak request","S"+job.peak_power]]) {
    const d=el("div","");d.append(el("label",label),el("strong",value));$("metrics").append(d);
  }
  for(const issue of job.errors){const n=el("p",issue);n.className="error";$("notes").append(n);}
  for(const note of job.warnings)$("notes").append(el("p",note));
  if(hand){
    const issue=text=>{const n=el("p",text);n.className="error";$("notes").append(n);};
    if(hand.fit_prompt)issue("Laserbox may offer to fit this drawing. Resizing changes scale. Verify both dimensions.");
    if(!hand.width || !hand.height)$("notes").append(el("p","Check the line’s nonzero length and avoid resizing the zero dimension."));
    if(hand.variable_power)$("notes").append(el("p","The SVG loses variations in requested power. Scan lines remain individual vector strokes."));
    if(job.review?.possible_repeats){
      const r=job.review;
      issue(r.repeated_mm.toFixed(2)+" mm overlaps earlier marks across "+r.possible_repeats+" strokes, including "+
        r.reversed_repeats+" in reverse and "+r.partial_repeats+" partial overlaps. Check whether extra passes are intentional.");
    }
    if(hand.horizontal)$("notes").append(el("p",hand.explicit_y+" of "+hand.horizontal+" marked horizontal moves repeat Y. Y words affect the motion model in the Motion tab."));
    if(hand.near_collinear_feed_changes)issue(hand.near_collinear_feed_changes+" feed changes across nearly straight G1 moves, first at line "+hand.first_feed_change_line+". These joins are available in the Motion tab.");
    $("notes").append(el("p","SVG contains marked geometry only. Check orientation and process settings in the stock app."));
  }
  $("notes").append(el("p","The selected workspace uses the top left as (0, 0), with Y increasing downward. Verify other file origins. Dashed lines show travel."));
}
async function loadPreview(data,example=false) {
  try {const result=await query(example?"/api/example":"/api/preview",data,30000); lastRevision=-1; preview(result);}
  catch(e){announce(e.message);}
}
const units={length:"mm",start:"mm/s",speed:"mm/s",acceleration:"mm/s²",jerk:"mm/s³"};
let sequence=0, simulationTimer, axes=false, joining=false;
function axisView(on,pair=false){
  joining=pair;
  $("join").setAttribute("aria-pressed",String(pair));
  $("pair-inputs").hidden=!pair;
  $("rates").hidden=pair;
  axes=on;
  $("words").setAttribute("aria-pressed",String(on));
  $("curve").setAttribute("aria-pressed",String(!on&&!pair));
  $("trace-a").textContent=pair?"Stop at join":on?"X alone":"Stock model";
  $("trace-b").textContent=pair?"Planned join":on?"X and unchanged Y":"Jerk-limited curve";
  $("model-note").textContent=pair?
    "Two collinear segments from rest to rest. The candidate plans braking before the next speed limit. Compare with a full stop at the join. Both are hypothetical jerk-limited profiles." : on?
    "Same horizontal distance, different axis words. The ST407 release uses the listed axes to choose limits. This compares one isolated line at compiled defaults.":
    "One straight move at a time. These are hypothetical inputs. Changing them never alters the controller.";
  for(const key of Object.keys(units)){
    const hide=pair?["length","start","speed"].includes(key):on&&["start","acceleration","jerk"].includes(key);
    $(key).hidden=hide;document.querySelector('label[for="'+key+'"]').hidden=hide;
  }
  simulate();
}
function showDesktop(d){
  const a=d.vector,b=d.raster;
  entries($("desktop"), [
    ["Requested feed",Number(a.feed_mm_min.toFixed(2))+" mm/min"],
    ["Vector P fields · X / Y",a.m32_p+" / "+a.m33_p],
    ["Bitmap P fields · X / Y",b.m32_p+" / "+b.m33_p],
    ["Rapid · vector / bitmap",a.rapid_mm_min+" / "+b.rapid_mm_min+" mm/min"],
    ["Bitmap pitch at setting 300",b.pitch_mm.toFixed(5)+" mm"]
  ]);
}
function simulate(){
  const inputs={};
  for(const [key,unit] of Object.entries(units)){
    inputs[key]=Number($(key).value);
    $(key+"-v").textContent=inputs[key].toLocaleString()+" "+unit;
  }
  const n=++sequence;
  clearTimeout(simulationTimer);
  if(axes)inputs.start=1;
  if(!joining && (inputs.start>=inputs.speed || (axes && inputs.speed<=5))){
    $("chart").getContext("2d").clearRect(0,0,1440,610);
    $("measurements").replaceChildren();
    $("desktop").replaceChildren();
    $("sim-result").textContent=axes?"Set speed above the 5 mm/s model entry rate.":"Set entry speed below top speed.";
    return;
  }
  simulationTimer=setTimeout(async()=>{
    try {
      let d, joined;
      if(joining){
        const args={
          lengths_mm:[$("first-length").valueAsNumber,$("next-length").valueAsNumber],
          caps_mm_s:[$("first-rate").valueAsNumber,$("next-rate").valueAsNumber],
          acceleration:inputs.acceleration,jerk:inputs.jerk
        };
        joined=await query("/api/junctions",JSON.stringify(args));
        if(n!==sequence)return;
        const item=(samples,seconds)=>({samples,seconds,peak:Math.max(...samples.map(row=>row[1]))});
        d={stock:item(joined.exact_stop_samples,joined.exact_stop_seconds),smooth:item(joined.samples,joined.seconds)};
      }else{
        const data=await query("/api/motion",JSON.stringify(inputs));
        if(n!==sequence)return;
        showDesktop(data.desktop);
        const replay=data.axes;
        if(axes && !replay.modeled)throw Error(replay.reason);
        const traceItem=a=>({...a,peak:a.peak_mm_s});
        d=axes?{stock:traceItem(replay.x_only),smooth:traceItem(replay.explicit_xy),steps:replay.steps}:data;
      }
      const chart=$("chart").getContext("2d"),t=Math.max(d.stock.seconds,d.smooth.seconds);
      const max=Math.max(d.stock.peak,d.smooth.peak)*1.08;
      const tx=v=>113+v/t*1250,ty=v=>528-v/max*460;
      chart.clearRect(0,0,1440,610);chart.font="23px system-ui";
      chart.strokeStyle="#426063";chart.fillStyle="#bcd1cf";chart.lineWidth=1.8;
      chart.textAlign="left";chart.fillText("mm/s",28,38);
      for(let i=0;i<=4;i++){
        const x=tx(t*i/4),y=ty(max*i/4);
        chart.beginPath();chart.moveTo(113,y);chart.lineTo(1363,y);chart.moveTo(x,68);chart.lineTo(x,528);chart.stroke();
        chart.textAlign="right";chart.fillText((max*i/4).toFixed(1),95,y+7);
        chart.textAlign="center";chart.fillText((t*i/4).toFixed(3)+"s",x,573);
      }
      chart.lineJoin="round";chart.lineCap="round";chart.lineWidth=5;
      for(const [trace,color] of [[d.stock,"#ffb565"],[d.smooth,"#9ef5bb"]]){
        chart.strokeStyle=color;chart.beginPath();
        for(const [time,speed] of trace.samples) chart.lineTo(tx(time),ty(speed));
        chart.stroke();
      }
      $("measurements").replaceChildren();
      const last=joining?["At join",Number(joined.junctions[1].speed_mm_s.toFixed(3))+" mm/s"]:["Steps",d.steps.toLocaleString()];
      if(joining){
        const join=joined.junctions[1];
        chart.fillStyle="#9ef5bb";chart.beginPath();chart.arc(tx(join.time_s),ty(join.speed_mm_s),10,0,Math.PI*2);chart.fill();
      }
      for (const [label,value] of [[$("trace-a").textContent,d.stock.seconds.toFixed(4)+" s"],[$("trace-b").textContent,d.smooth.seconds.toFixed(4)+" s"],last]){
        const field=el("div","");field.append(el("label",label),el("strong",value));$("measurements").append(field);
      }
      $("sim-result").textContent=joining?
        "The marker is the planned join at "+Number(joined.junctions[1].position_mm.toFixed(3))+" mm, after "+joined.junctions[1].time_s.toFixed(4)+" s. The candidate respects both feed limits and crosses with zero acceleration." : axes?
        "X alone uses a cap of "+d.stock.cap_mm_s.toFixed(2)+" mm/s and a nominal acceleration of 2,800 mm/s². With Y included the cap is "+d.smooth.cap_mm_s.toFixed(2)+" mm/s and acceleration is 800 mm/s²." :
        "Peak speeds in this model are "+d.stock.peak.toFixed(2)+" and "+d.smooth.peak.toFixed(2)+" mm/s. Stock reached level "+d.stock.max_level+" of 64. Its last timer rate corresponds to "+d.stock.exit.toFixed(2)+" mm/s.";
    }catch(e){if(n===sequence){
      $("chart").getContext("2d").clearRect(0,0,1440,610);
      $("measurements").replaceChildren();$("desktop").replaceChildren();
      $("sim-result").textContent=e.message;
    }}
  },95);
}
let check=null;
const readout=$("mark-readout");
function coords(event){
  const c=$("frame"),r=c.getBoundingClientRect(),scale=Math.min(r.width/c.width,r.height/c.height);
  const x=(event.clientX-r.left-r.width/2)/scale+c.width/2, y=(event.clientY-r.top-r.height/2)/scale+c.height/2;
  if (x<0 || y<0 || x>=c.width || y>=c.height)return null;
  return [x,y];
}
function endCheck(){
  check=null;
  ++pointEpoch;$("grid-pos").textContent="Click a point to inspect its position on the calibration grid.";
  $("snap-result").textContent="";
  $("lens").hidden=$("save-check").hidden=$("undo").disabled=$("cancel-check").disabled=true;
  $("flat").disabled=frozen;$("mark").disabled=!lastImage||$("flat").checked;
  $("paperW").disabled=$("paperH").disabled=$("tolerance").disabled=false;
  $("freeze").disabled=!lastImage;
  readout.textContent="A new check needs a frozen image of the printed sheet.";
  renderImage();
}
function snapMarker(pixel,letter){
  const side=128,x=Math.floor(pixel[0])-64,y=Math.floor(pixel[1])-64;
  if(x<0||y<0||x+side>lastImage.naturalWidth||y+side>lastImage.naturalHeight)return null;
  const patch=el("canvas","");
  patch.width=patch.height=side;
  const surface=patch.getContext("2d");
  surface.drawImage(lastImage,x,y,side,side,0,0,side,side);
  const point=globalThis.LaserboxFiducial?.snap(surface.getImageData(0,0,side,side),pixel[0]-x,pixel[1]-y,letter);
  return point ? [point.pixel[0]+x,point.pixel[1]+y] : null;
}
async function markPoint(pixel,manual){
  const source=check;
  if (!source || source.pending)return;
  const adding=source.points.length<7;
  if(adding){
    const letter="ABCDEFG"[source.points.length];
    if(!manual && $("snap-mark").checked){
      const corrected=snapMarker(pixel,letter);
      if(!corrected){
        $("snap-result").textContent="No clear "+letter+" mark. Retry or turn off centre finding.";
        return;
      }
      $("snap-result").textContent=letter+" adjusted "+Math.hypot(pixel[0]-corrected[0],pixel[1]-corrected[1]).toFixed(1)+" px. Verify the circle.";
      pixel=corrected;
    }else $("snap-result").textContent=letter+" placed manually.";
    source.points.push(pixel);
  }
  $("undo").disabled=!source.points.length;
  renderImage();
  if(source.points.length<7){
    readout.textContent="Select the centre of "+"ABCDEFG"[source.points.length]+" in the frozen image.";
    return;
  }
  source.pending=true;
  try{
    const result=await query("/api/sheet",JSON.stringify({grid_id:grid.id,...source.data,points:source.points,inspect:adding?null:pixel}));
    if (source!==check)return;
    source.proof=result.record||result.failed_observation;
    source.valid=result.within_tolerance;
    $("save-check").textContent=result.within_tolerance?"Save measurements":"Save failed observation";
    $("save-check").hidden=!source.proof;
    readout.textContent=(result.within_tolerance?"Within selected tolerance. ":"Outside selected tolerance. ")+
      "Maximum anchor error "+result.anchor_stats.max.toFixed(2)+" mm. Independent errors at E, F and G are "+result.residuals.map(n=>n.toFixed(2)).join(", ")+" mm. "+
      (result.within_tolerance?"Click inside A–D to inspect distances from A.":"Check the print scale, clicks and sheet height.");
    if(!adding && result.within_tolerance) $("grid-pos").textContent=result.relative_mm?
      "From A  ·  "+result.relative_mm.map(n=>n.toFixed(2)).join(", ")+" mm":"Outside the measured area";
  }catch(e){if(source===check)readout.textContent=e.message+" Undo the last point or restart.";}
  finally{source.pending=false;}
}
function initCheck(){
  $("mark").onclick=()=>{
    const width=Number($("paperW").value),height=Number($("paperH").value),tolerance=Number($("tolerance").value);
    if (!lastImage || current.state!=="P_IDLE")return announce("An idle machine and a live frame are needed.");
    if (!(width>=170&&width<=190&&height>=110&&height<=130&&tolerance>0&&tolerance<=500))return announce("Enter the measured spans and a positive tolerance.");
    if($("flat").checked)return announce("Return to the raw camera before starting a paper check.");
    if(!frozen)$("freeze").click();
    if(!frozen||!lastImage)return;
    ++pointEpoch;$("grid-pos").textContent="Check the seven printed marks.";
    $("flat").checked=$("mesh").checked=false;
    $("flat").disabled=$("freeze").disabled=$("mark").disabled=true;
    $("paperW").disabled=$("paperH").disabled=$("tolerance").disabled=true;
    check={points:[],data:{width,height,tolerance}};
    $("cancel-check").disabled=false;$("lens").hidden=false;
    readout.textContent="Select the centre of A in the frozen image.";
    renderImage();
  };
  $("undo").onclick=()=>{
    if(!check||check.pending)return;
    check.points.pop();check.proof=null;
    ++pointEpoch;$("grid-pos").textContent="Checking printed marks.";
    $("snap-result").textContent="";
    $("save-check").hidden=true; $("undo").disabled=!check.points.length;
    readout.textContent="Select the centre of "+"ABCDEFG"[check.points.length]+" again.";
    renderImage();
  };
  $("cancel-check").onclick=()=>{endCheck();if(frozen)$("freeze").click();};
  $("save-check").onclick=()=>{
    if(!check?.proof)return;
    const a=el("a","");a.href=URL.createObjectURL(new Blob([JSON.stringify(check.proof,null,2)],{type:"application/json"}));
    a.download=check.valid?"Laserbox-sheet-measurements.json":"Laserbox-sheet-outside-tolerance.json";
    a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
  };
  $("frame").onpointermove=e=>{
    if(!check || !lastImage)return;
    const p=coords(e);if(!p)return;
    const g=$("lens").getContext("2d");
    g.fillStyle="#162f2a";g.fillRect(0,0,176,176);
    g.drawImage(lastImage,p[0]-24,p[1]-24,48,48,0,0,176,176);
    g.strokeStyle="#ff5454";g.lineWidth=2;g.beginPath();
    g.moveTo(0,88);g.lineTo(176,88);g.moveTo(88,0);g.lineTo(88,176);g.stroke();
  };
}
function invalidateInspection(){
  lab.invalidateReport();
  reviewLab.resetStock();
}
function saveJson(name,data){
  const a=el("a","");
  a.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
  a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
}
async function init(){
  session=await query("/api/session");
  grid=session.has_grid===false ? null : await query("/api/grid");
  if(!grid){
    for(const id of ["mesh","flat","overlay","copy","copy2","mjpeg"]) $(id).disabled=true;
    $("grid-pos").textContent="Camera grid unavailable. Run setup again to refresh calibration.";
  }
  if(session.session!=="network"){
    for(const button of document.querySelectorAll("[data-record]")){
      button.onclick=async()=>{
        const command=button.dataset.record;
        if(command==="clear"&&!confirm("Discard the recorded session?"))return;
        try{
          const data=await query("/api/observation",JSON.stringify(command));
          if(command==="export")saveJson("Laserbox-session.json",data);
          else showObservation(data);
        }catch(error){announce(error.message);}
      };
    }
    $("device-files").hidden=!!session.simulated;
    $("level-option").hidden=!session.backup?.lighting;
    if(session.backup?.available){
      const button=$("lv-backup"), note=$("lv-backup-note");
      $("backup-tools").hidden=false;
      note.textContent=session.backup.saved.length?"Last local backup: "+session.backup.saved[0]:"Saved locally only. No restore or firmware writes.";
      button.onclick=async()=>{
        button.disabled=true;
        note.textContent="Reading settings and calibration. Leave the machine idle.";
        try{
          const saved=await query("/api/live/backup","",100000);
          note.textContent="Saved "+saved.saved+" files in backups/"+saved.name+"."+
            (saved.missing.length?" Unavailable: "+saved.missing.join(", ")+".":"");
          if(saved.lighting)$("level-option").hidden=false;
        }catch(error){note.textContent=error.message;}
        finally{button.disabled=false;}
      };
    }
  }
  if(session.simulated){
    document.querySelector('[data-view="live"]').textContent="Simulated laser";
    $("pair").disabled=$("more-lb").disabled=$("design").disabled=true;
    $("design-label").classList.add("disabled");
    $("connection-description").textContent="Demo mode uses a simulated device. Do not select a physical laser in LightBurn to try the demo.";
    $("grbl-description").textContent="For offline playback, choose Toolpath → Example or open a local G-code file.";
    $("preview-console-hint").hidden=true;
    document.querySelector("#lv-drop p").textContent="Choose a saved file to test the simulated upload. Use Toolpath for playback.";
    $("lv-down").querySelector("p:last-child").textContent="Start laserbox demo again to reconnect to the simulator.";
    $("strip-stop").textContent="Stop simulation";
    $("strip-open").textContent="Open simulator";
    liveView.show(false);
  }
  for(const tab of document.querySelectorAll("[data-view]")) tab.onclick=()=>panel(tab.dataset.view);
  $("settings").onclick=()=>panel("setup");
  for(const key of Object.keys(units))$(key).oninput=simulate;
  $("reset-motion").onclick=()=>{
    for (const key of Object.keys(units)) $(key).value=$(key).defaultValue;
    for (const item of document.querySelectorAll("#pair-inputs input"))item.value=item.defaultValue;
    simulate();
  };
  $("curve").onclick=()=>axisView(false);
  $("join").onclick=()=>axisView(false,true);
  for(const node of document.querySelectorAll("#pair-inputs input"))node.oninput=simulate;
  $("compare-pair").onclick=()=>{
    const pair=job?.handoff?.straight_pair;
    if(!pair)return;
    for(const [i,key] of ["first","next"].entries()){
      $(key+"-length").value=pair.lengths_mm[i];
      $(key+"-rate").value=pair.caps_mm_s[i];
    }
    axisView(false,true);panel("motion");
    announce("First matching straight pair. Feed changes at line "+pair.line+".");
  };
  $("words").onclick=()=>axisView(true);
  $("travel").onchange=drawPath;
  $("mesh").onchange=renderImage;
  function changeView(){
    resetLayout();cover("Switching view","Waiting for a fresh camera image.");
    $("grid-pos").textContent=$("flat").checked?"Nominal distances from the top left":"Raw camera pixels";
    startCamera();
  }
  $("flat").onchange=changeView;
  $("level").onchange=changeView;
  $("thickness").oninput=()=>{
    const wasVisible=$("overlay").checked;
    changeView();
    $("overlay").checked=wasVisible;layoutHint();
  };
  $("glare").onchange=renderImage;
  $("overlay").onchange=()=>{layoutHint();renderImage();};
  $("center").onclick=()=>{center=[245,145];invalidateInspection();layoutHint();renderImage();};
  $("on-bed").onclick=()=>{
    if(check)return announce("Finish the paper check first.");
    if(frozen&&!$("flat").checked)return announce("Resume the raw camera before switching views.");
    if(!$("flat").checked){$("flat").checked=true;changeView();}
    $("overlay").checked=true;layoutHint();panel("camera");renderImage();
  };
  $("compare-line").onclick=()=>{
    const sample=job?.handoff?.sample;
    if(!sample)return;
    $("length").value=sample.length;
    $("speed").value=sample.speed;
    axisView(true);panel("motion");
    announce("Longest eligible horizontal move, line "+sample.line+". Modeled alone with slider precision.");
  };
  $("freeze").onclick=()=>{
    if(!frozen&&(!lastImage||Date.now()-frameStamp>5000)){
      cover("Checking the camera","Waiting for a fresh frame.");startCamera();return;
    }
    frozen=!frozen; $("freeze").textContent=frozen?"Resume":"Freeze";
    $("flat").disabled=$("thickness").disabled=$("level").disabled=frozen;
    if(!frozen){resetLayout();cover("Checking the camera","Waiting for a fresh frame.");}
    layoutHint();
    if (frozen) { ++frameSeq; clearTimeout(refreshTimer); $("camera-state").textContent="Frozen · received "+new Date(frameStamp).toLocaleTimeString(); }
    else startCamera();
  };
  $("frame").onclick=async ev=>{
    const p=coords(ev);if(!p)return;
    if(check)return markPoint(p,ev.shiftKey);
    const [x,y]=p;
    if ($("flat").checked){
      if(lab.cutPoint(p))return;
      $("grid-pos").textContent="Nominal · "+(x/4).toFixed(2)+", "+(y/4).toFixed(2)+" mm from top left";
      if(frozen && $("overlay").checked && job?.handoff?.fits){
        const w=job.handoff.width/2,h=job.handoff.height/2;
        if(x/4<w||x/4>490-w||y/4<h||y/4>290-h)return announce("That centre would clip the drawing.");
        center=[x/4,y/4];invalidateInspection();layoutHint();renderImage();
      }
      return;
    }
    const epoch=++pointEpoch;
    const result=await query("/api/point?x="+x+"&y="+y);
    if(epoch!==pointEpoch||check||$("flat").checked||!lastImage)return;
    $("grid-pos").textContent=result.grid ? Math.round(x)+", "+Math.round(y)+" px  ·  Grid "+result.grid.map(n=>n.toFixed(2)).join(", ") : "Outside the calibrated region";
  };
  document.addEventListener("visibilitychange",async()=>{
    if(document.hidden){++frameSeq;clearTimeout(refreshTimer);return;}
    $("frame").inert=true;
    if(!frozen)cover("Checking the camera","Waiting for a fresh frame.");
    try{await update();}finally{$("frame").inert=false;startCamera();}
  });
  async function copy(url) {
    try { await navigator.clipboard.writeText(url);announce("Local camera URL copied"); }
    catch { window.prompt("Copy the local camera URL",url); }
  }
  $("copy").onclick=$("copy2").onclick=()=>copy(session.camera);
  $("mjpeg").onclick=()=>copy(session.camera.replace("snapshot.jpg","stream.mjpg"));
  $("flat-url").onclick=()=>{if(flatSource())copy(flatSource());};
  $("history").onchange=async()=>{
    const result=await query("/api/preview?revision="+$("history").value);
    if(result.revision)preview(result);else announce("This preview has expired.");
  };
  $("demo").onclick=()=>loadPreview("G21 G90 G94\nM5\nG0 X145 Y80\nM4 S0\nG1 X250 Y240 S250 F1000\nX355 Y80 S500\nX145 Y80 S750\nM5\nG0 X215 Y110\nM4 S0\nG1 X250 Y165 S900\nX285 Y110\nX215 Y110\nM5\nM2\n",true);
  $("gcode").onchange=async ev=>{
    const f=ev.target.files[0]; if (!f) return; ev.target.value="";
    if(f.size>16*1024*1024) return announce("Choose a file under 16 MiB.");
    await loadPreview(f);
  };
  $("clear").onclick=async ()=>{await query("/api/clear","");updateHistory([]);preview(null);};
  $("design").onchange=async ev=>{
    const f=ev.target.files[0]; if (!f) return; ev.target.value="";
    const ext=f.name.split(".").pop().toLowerCase();
    if(!["svg","dxf"].includes(ext) || f.size>8*1024*1024) return announce("Choose an SVG or DXF up to 8 MiB.");
    if (!confirm("Add "+f.name+" to the open LightBurn project? The existing drawing will be kept.")) return;
    try {await query("/api/design/"+ext,f);announce("Import accepted. Check the drawing in LightBurn.");}
    catch(e){announce(e.message);}
  };
  $("pair").onclick=async ()=>{
    $("pair").disabled=true;
    try{announce("Approve the connection in LightBurn within 30 seconds.");showProject(await query("/api/pair","",45000));}
    catch(e){announce(e.message);$("pair").disabled=false;}
  };
  $("exit").onclick=async()=>{
    if (!confirm("Quit the dashboard and discard its previews? The driver for LightBurn keeps running."))return;
    try{await query("/api/quit","");}finally{location.replace("about:blank");}
  };
  setInterval(()=>{
    const age=Math.floor(Date.now()/1000-lastSample);
    $("sample").textContent=lastSample && age>=0 && age<8 ? "Updated "+age+" s ago":"No recent sample";
    if (lastSample && age>=8 && current?.online) showStatus({device:{online:false,state:"OFFLINE",message:"Status expired. Waiting for a fresh reading."},preview:{revision:0}});
  },1000);
  initPlayer();initCheck();lab.init();reviewLab.init();preview(null);
  function followHash(){
    if(location.hash==="#toolpath")panel("job");
    if(location.hash==="#live")panel("live");
  }
  followHash();
  window.addEventListener("hashchange",followHash);
  liveView.init(); shop.init();
  update();
}
init().catch(()=>announce("The dashboard could not start. Reload the page, or run laserbox doctor."));
