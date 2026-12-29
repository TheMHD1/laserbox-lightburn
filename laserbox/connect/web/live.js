"use strict";
/* The Live page. Everything shown comes from the live driver through the dashboard. The page
   never decides that a start is allowed. It draws a Start button only while the driver says so. */
const liveView=(()=>{
  const PHASES={sending:"Uploading",preparing:"Preparing",waiting:"Ready. Press the button on the Laserbox",
    running:"Running",paused:"Paused. Press the button on the Laserbox to continue"};
  const OUTCOMES={ended:"Finished",stopped:"Stopped",cancelled:"Cancelled",fault:"Fault",unknown:"End not known"};
  const SENSORS={lid:"Lid",water_c:"Water",cpu_c:"Controller",laser_hours:"Job hours",purifier_run_on_s:"Purifier run-on",
    drawer_check:"Drawer check",filter_check:"Filter check",purifier_check:"Purifier check",other_programs:"Other programs connected"};
  const ALWAYS=["lid","water_c","cpu_c"], UNITS={c:" °C",hours:" h",h:" h",s:" s"};
  let shown=false, state=null, timer=null, serial=0, cursor=0, instance=null, jobsKey="", settings=null;
  let moveAsked=0, confirmLast=null, bed=null, bedTimer=null, bedKey="", lines=null, presets=[], presetNote="", events=[], water=[];
  const running=()=>!!state?.running, job=()=>running()?state.job:null;
  // Through the network gateway. It refuses starting and moving, and nobody there can see the machine.
  const remote=()=>session.session==="network";
  const can=name=>running()&&state.can.includes(name);
  const put=(id,text)=>{if($(id).textContent!==text)$(id).textContent=text;};
  const num=(n,digits=1)=>Number(n.toFixed(digits));
  const ago=s=>s<90?Math.round(s)+" s":s<5400?Math.round(s/60)+" min":num(s/3600)+" h";
  const clock=unix=>new Date(unix*1000).toLocaleString([], {dateStyle:"medium",timeStyle:"short"});
  const heightOf=j=>j?.thickness_mm??state?.thickness?.mm??state?.thickness?.last_mm??3;
  function button(text,work,label){const b=el("button",text);b.onclick=work;if(label)b.setAttribute("aria-label",label);return b;}

  async function act(body,quiet=false){
    try{
      const result=await query("/api/live/action",JSON.stringify(body),15000);
      if(!quiet)announce(result.message);
      return true;
    }catch(e){
      if(["stop","pause"].includes(body.action))alarm(e.message.startsWith("NOT CONFIRMED")?e.message:
        body.action.toUpperCase()+" NOT CONFIRMED. "+(e.name==="TimeoutError"?"No answer.":e.message)+" If the laser is working, open the lid.");
      else announce(e.message);
      return false;
    }finally{poll();}
  }
  function alarm(text){$("lv-unconfirmed").hidden=!text;put("lv-unconfirmed",text||"");if(text)announce(text);}
  function stop(){alarm("");act({action:"stop"});}

  // ---------------------------------------------------------------- state
  async function poll(){
    const mine=++serial;clearTimeout(timer);
    let next;
    try{next=await query("/api/live/state"+(shown&&!document.hidden?"?attending=1":""),undefined,6000);}
    catch(e){next={running:false,message:e.message,lost:true};}
    if(mine!==serial)return;
    // One missed answer must not take the Stop button away during a job.
    const lostJob=!next.running?(state?.running?state.job:state?.lostJob):null;
    state=next;state.lostJob=lostJob||null;
    render();
    if(running())news();
    const quick=shown||state.job||state.lostJob;
    timer=setTimeout(poll,document.hidden?5000:quick?1000:running()?4000:10000);
  }
  async function news(){
    if(instance!==state.instance){instance=state.instance;cursor=0;events=[];settings=null;jobsKey="";}
    try{
      const page=await query("/api/live/events?since="+cursor);
      if(page.instance!==instance)return;
      const fresh=page.events.filter(e=>e.id>cursor);
      if(fresh.length){cursor=page.next;events=fresh.reverse().concat(events).slice(0,30);drawEvents();}
      if(!shown)return;
      if(can("jobs")){
        const last=state.last_job,key=[state.job?.id,state.job?.phase,last?.id,last?.outcome,last?.after_unix].join();
        if(key!==jobsKey){drawJobs((await query("/api/live/jobs")).jobs);jobsKey=key;}
      }
      if(!settings)drawSettings(await query("/api/live/settings"));
    }catch{/* The next poll reports a missing driver. */}
  }

  function render(){
    const j=job(), lost=!running()&&state.lostJob, up=running();
    $("lv-down").hidden=up||!!lost;$("lv-job").hidden=!up&&!lost;
    put("lv-down-text",state.message||"");
    for(const card of document.querySelectorAll("#live .lv-card"))
      if(!["lv-down","lv-job","lv-move"].includes(card.id))card.inert=!up;
    $("live").classList.toggle("lv-off",!up);
    strip(j,lost);
    const machine=state.machine;
    let phase,advice="";
    if(lost){phase="Contact with the driver is lost";advice="The last job may still be running. Watch the machine. Open the lid if anything looks wrong.";}
    else if(!up)phase="Not running";
    else if(j){
      phase=j.stopping?"Stopping. Waiting for the machine to confirm":PHASES[j.phase]||"Working";
      if(j.phase==="waiting"&&!j.stopping)advice="Check the outline on the bed photo below, close the lid and press the button on the machine.";
      if(machine.online===false)advice="The machine is not answering. Watch it and open the lid if anything looks wrong.";
      if(j.phase==="running")advice="Stay with the machine while the laser is working.";
    }else{
      const l=state.last_job;
      phase=machine.online===true?(state.head?.moving===true?"The head is moving":"Ready for a job"):machine.online===false?"Laserbox not connected":"Checking the Laserbox";
      advice=machine.online===false?machine.message||"Check its power and its USB or network cable.":
        l?.outcome?"Last job: "+(l.message||OUTCOMES[l.outcome]+"."):"Send a job from LightBurn with Start, using the device Laserbox LIVE.";
    }
    if(session?.simulated){
      if(lost||!up){phase="Simulator unavailable";advice="Restart laserbox demo to reconnect.";}
      else if(j){
        phase=j.stopping?"Stopping simulation":j.phase==="waiting"?"Simulated upload ready":
          j.phase==="paused"?"Simulation paused":"Simulated job";
        advice="Use Stop to clear this simulated job. Use Toolpath to play a preview.";
      }else{
        phase="Simulator ready";
        advice="Choose Toolpath → Example to play a local preview. No hardware or LightBurn connection is needed.";
      }
    }
    put("lv-phase",phase);put("lv-advice",advice);put("lv-name",j?.name||"");
    $("lv-progress").hidden=!j||j.progress_pct===null;
    if(j?.progress_pct!=null)$("lv-progress").value=j.progress_pct;
    put("lv-facts",j?facts(j):"");
    // The machine reports only problems, so nothing here may look like a confirmation.
    const air=up?state.exhaust:null;
    put("lv-exhaust",air?.text||"");$("lv-exhaust").className=badAir(air)?"lv-alarm":"";
    const water=up?state.cooling:null;       // missing from an older driver
    put("lv-cooling",water?.text||"");$("lv-cooling").className=badWater(water)?"lv-alarm":"";
    put("exhaust",air?.text||"Check by hand");$("exhaust").classList.toggle("error",badAir(air));
    const busy=j||lost;
    const moving=up&&state.head?.moving===true;
    $("lv-stop").disabled=!busy&&!moving;
    $("lv-pause").disabled=!(j?.phase==="running"&&!j.stopping)&&!(lost&&lost.phase==="running");
    if(!busy&&!moving)alarm("");
    if(!up)return void($("lv-start").hidden=true);
    // The driver decides. This page adds its own question, also when LightBurn has allowed moving.
    if(!state.head?.allowed&&Date.now()-moveAsked>3000)moveAsked=0;
    const free=!!state.head?.allowed&&!!moveAsked&&!j;
    drawStart(j);drawSensors();drawThickness();drawCare();
    $("lv-measure").hidden=remote()||!can("measure");$("lv-measure").disabled=!free;$("lv-set").disabled=!can("thickness");
    $("lv-home").hidden=!can("home");$("lv-home").disabled=!free;
    for(const b of document.querySelectorAll("[data-jog]")){b.hidden=!can("jog");b.disabled=!free;}
    $("lv-move").hidden=remote()||!can("home")&&!can("jog");$("lv-move").inert=!!j;
    $("lv-allow").hidden=free;$("lv-end").hidden=!state.head?.allowed;
    put("lv-head",moving?"The head is moving. Stop works.":state.head?.x!=null&&state.head.y!=null?
      "Last commanded position X "+num(state.head.x)+", Y "+num(state.head.y)+" mm. It is not measured.":"The head position is not known.");
    $("lv-file").disabled=!can("submit")||!!j;
    for(const b of document.querySelectorAll("[data-resend]"))b.disabled=!can("resend")||!!j;
    showBed();
  }
  function facts(j){
    return [j.kind==="outline"?"Outline, laser off":j.kind==="engrave"?"Engraving":j.kind==="cut"?"Cut or line":"",
      j.progress_pct!==null?num(j.progress_pct)+"%":"",j.elapsed_s!==null?ago(j.elapsed_s)+" so far":"",
      j.thickness_mm!==null?j.thickness_mm+" mm material":"",j.peak_power_pct!==null&&j.kind!=="outline"?"up to "+num(j.peak_power_pct)+"% power":"",j.air&&j.kind!=="outline"?"air assist "+j.air:"",
      j.bounds?span(j.bounds):""].filter(Boolean).join(" · ");
  }
  const badAir=air=>["failed","not_connected","low"].includes(air?.state), badWater=water=>["failed","problem"].includes(water?.state);
  const span=b=>"X "+num(b[0])+" to "+num(b[2])+", Y "+num(b[1])+" to "+num(b[3])+" mm";
  function strip(j,lost){
    const moving=running()&&state.head?.moving===true,visible=!shown&&!!(j||lost||moving);
    $("live-strip").hidden=!visible;
    if(visible&&session?.simulated)return put("strip-text","SIMULATION · "+(lost?"Connection lost":"Simulated job"));
    if(visible)put("strip-text",!j&&!lost?"THE HEAD IS MOVING":"REAL JOB · "+(lost?"contact with the driver is lost":j.stopping?"Stopping":PHASES[j.phase]||"Working")+
      (j?.progress_pct!=null?" · "+num(j.progress_pct,0)+"%":"")+(running()&&badAir(state.exhaust)?" · "+state.exhaust.text:"")+(running()&&badWater(state.cooling)?" · "+state.cooling.text:""));
  }
  function drawStart(j){
    if(session?.simulated){$("lv-start").hidden=true;return;}
    const g=state.attended_start,waiting=j?.phase==="waiting"&&!j.stopping,counting=g.countdown_s!==null;
    $("lv-start").hidden=remote()?!waiting&&!g.armed:!g.available||!(waiting||g.armed);
    if($("lv-start").hidden)return;
    if(remote()){
      put("lv-start-title","Start at the Laserbox");
      $("lv-arm").hidden=$("lv-go").hidden=true;$("lv-disarm").hidden=!g.armed;put("lv-disarm",counting?"Cancel the start":"Withdraw");
      return put("lv-start-text",counting?"STARTING IN "+Math.ceil(g.countdown_s)+", from the computer at the Laserbox.":
        "You are on another computer. A person at the Laserbox starts the job with its button.");
    }
    const ready=g.armed&&waiting&&!g.blocked_reason&&!counting;
    $("lv-arm").hidden=g.armed;$("lv-disarm").hidden=!g.armed;$("lv-go").hidden=!ready;
    put("lv-disarm",counting?"Cancel the start":"Withdraw");
    put("lv-start-text",counting?"STARTING IN "+Math.ceil(g.countdown_s)+". Be at the machine, watching it.":
      g.armed?(g.blocked_reason||(waiting?"Only start when you are standing at the machine, watching it, with the right material in place.":"No job is waiting."))+
        (g.expires_in_s!==null?" Permission ends in "+ago(g.expires_in_s)+".":""):
      (g.blocked_reason?g.blocked_reason+" ":"")+"Normally you press the button on the machine. You can allow this computer to start the waiting job for a short time while you stand at the machine.");
  }
  function drawSensors(){
    const m=state.machine;
    mark("lv-link",m.online===true?"Connected":m.online===false?"Not connected":"Unknown",m.online===true?"good":"warn");
    const rows=[],silent=[];
    const label=key=>{const t=SENSORS[key]||key.replace(/_(c|s|h)$/,"").replaceAll("_"," ");return t[0].toUpperCase()+t.slice(1);};
    for(const [key,r] of Object.entries(state.sensors)){
      if(key==="state")continue;
      if(r.value===null){if(ALWAYS.includes(key))rows.push([label(key),"Unknown"]);else silent.push(label(key).toLowerCase());continue;}
      let text=typeof r.value==="number"?num(r.value)+(UNITS[key.split("_").at(-1)]||""):typeof r.value==="boolean"?(r.value?"Yes":"No"):
        r.value[0].toUpperCase()+r.value.slice(1).replaceAll("_"," ");
      if(r.stale)text+=" · not confirmed"+(r.age_s!==null?", "+ago(r.age_s)+" old":"");
      rows.push([label(key),text]);
    }
    if(silent.length)rows.push(["Not reported",silent.join(", ")]);
    rows.push(["Machine state",m.state||"Unknown"],["LightBurn",state.lightburn_connected===true?"Connected":state.lightburn_connected===false?"Not connected":"Unknown"]);
    if(m.age_s!==null&&m.age_s>5)rows.push(["Last reading",ago(m.age_s)+" ago"]);
    const key=JSON.stringify(rows);
    if($("lv-sensors").dataset.key!==key){$("lv-sensors").dataset.key=key;entries($("lv-sensors"),rows);}
    const list=state.faults.map(f=>f.text);
    $("lv-faults").hidden=!list.length;
    if($("lv-faults").dataset.key!==list.join())$("lv-faults").replaceChildren(...list.map(t=>el("li",t)));
    $("lv-faults").dataset.key=list.join();
  }
  function drawEvents(){
    $("lv-events-empty").hidden=events.length>0;
    $("lv-events").replaceChildren(...events.map(e=>{
      const row=el("li","");row.className=e.level;
      const time=el("time",e.unix?new Date(e.unix*1000).toLocaleTimeString():"");
      row.append(time,el("span",(e.level==="fault"?"Fault: ":e.level==="warning"?"Warning: ":"")+e.text));return row;
    }));
  }

  // ------------------------------------------------------------- material
  function drawThickness(){
    const t=state.thickness;
    const ask=t.mm===null&&t.last_mm!=null;
    confirmLast.hidden=!ask||!can("thickness");
    if(ask)put("lv-confirm","Yes, it is "+t.last_mm+" mm");
    put("lv-thickness",ask?"not confirmed. Last time it was "+t.last_mm+" mm. Is that still right?":t.mm===null?"not set":t.mm+" mm"+(t.source==="measured"?" (measured)":t.source==="material"?" (from preset)":""));
  }
  async function setThickness(mm,source){
    if(!Number.isFinite(mm)||mm<0||mm>20)return announce("Enter a thickness from 0 to 20 mm.");
    await act({action:"thickness",mm,source});
  }
  function choosePreset(){
    const found=presets.find(p=>p.id===$("lv-preset").value),box=$("lv-advice-table");
    box.hidden=!found;if(!found)return;
    $("lv-mm").value=found.thickness_mm;
    const table=el("table",""),head=el("tr","");
    for(const h of ["Use","Power","Speed","Passes"]){const c=el("th",h);c.scope="col";head.append(c);}
    table.append(head);
    for(const s of found.settings){
      const row=el("tr","");
      row.append(el("td",{cut:"Cut",score:"Score",engrave:"Engrave"}[s.operation]),
        el("td",s.power_pct+"%"),el("td",s.speed_mm_s+" mm/s"),el("td",String(s.passes)));
      table.append(row);
    }
    box.replaceChildren(table,el("p","Suggestions only. Enter power, speed and passes in LightBurn's layers. "+presetNote));
    if(can("thickness"))setThickness(found.thickness_mm,"material");
  }

  // ------------------------------------------------------------------ bed
  function showBed(){
    if(!shown)return;
    const j=job(),key=j?[j.id,j.before_unix,heightOf(j)].join():"camera"+heightOf();
    if(key===bedKey)return;
    bedKey=key;clearTimeout(bedTimer);lines=null;bed.overlay(null);bed.clear();
    if(j)placement(j,key);else camera(key);
  }
  function drawLines(){
    const visible=lines&&$("lv-outline").checked;
    bed.overlay(visible?c=>bedView.lines(c,lines.segments,lines.bounds):null);
    $("lv-bed").setAttribute("aria-label",(bed.image?"Bed photo":"No bed photo")+(visible&&lines.bounds?" with the job outline at "+span(lines.bounds):""));
  }
  async function placement(j,key){
    if(j.before_unix===null)bed.clear("No bed photo was taken for this job.");
    await Promise.allSettled([
      j.before_unix===null?null:bed.load(bedView.jobUrl(j.id,"before",heightOf(j))),
      can("outline")?query("/api/live/jobs/"+j.id+"/outline").then(found=>{if(key===bedKey)lines=found;}):null]);
    if(key!==bedKey)return;
    lines=lines||(j.bounds?{bounds:j.bounds,segments:[]}:null);
    drawLines();
    put("lv-bed-note",(bed.image?"Photo taken "+clock(j.before_unix)+", before the upload. If the material has moved since then, press Stop and send the job again. ":"")+
      (lines?.bounds?"The job covers "+span(lines.bounds)+" from the top left. The photo can be a few millimetres off. ":"The job outline is not available. ")+
      (lines?.truncated?"Some lines are left out of this drawing. ":""));
  }
  async function camera(key){
    try{
      if(!document.hidden&&await bed.load(bedView.cameraUrl(heightOf()))&&key===bedKey)
        put("lv-bed-note","Live camera, corrected for "+heightOf()+" mm material"+(state.thickness?.mm==null?" (assumed, thickness not "+(state.thickness?.last_mm!=null?"confirmed":"set")+")":"")+".");
    }catch{if(key===bedKey)put("lv-bed-note","");}
    if(key!==bedKey)return;
    drawLines();
    bedTimer=setTimeout(()=>{if(key===bedKey)camera(key);},2500);
  }

  // ----------------------------------------------------------------- jobs
  const UPLOAD="\n\nIt is checked, uploaded, and then WAITS. Nothing starts until you press the button on the Laserbox.";
  const using=()=>state.thickness.mm===null?"The material thickness is not "+(state.thickness.last_mm!=null?"confirmed":"set")+", so it will be refused.":"It will be prepared for "+state.thickness.mm+" mm material.";
  async function send(url,data,text){
    if(!confirm(session?.simulated?"Send this file to the local simulator?":text+"\n\n"+using()+UPLOAD))return;
    try{
      const response=await query(url,data,35000);
      announce(session?.simulated?"Sent to the local simulator.":response.message);
    }catch(e){announce(e.message);}
    poll();
  }
  function sendFile(file){
    if(!file)return;
    if(!can("submit"))return announce("The live driver cannot take files now.");
    if(job())return announce("Wait until the current job has ended.");
    if(!/\.(nc|gc|gcode|gco|tap)$/i.test(file.name)||file.size>16*1024*1024)return announce("Choose a G-code file under 16 MiB.");
    send("/api/live/jobs?name="+encodeURIComponent(remote()?file.name.replace(/[^\w.-]/g,"-").slice(0,120):file.name.slice(0,120)),file,"Send “"+file.name+"” to the real laser?");
  }
  function drawJobs(list){
    $("lv-jobs-empty").hidden=list.length>0;
    $("lv-jobs").replaceChildren(...list.map(j=>{
      const row=el("li",""),name=j.name||"Untitled",box=el("div","");
      const word=j.outcome?OUTCOMES[j.outcome]:PHASES[j.phase]?"In progress":"Unknown result";
      const tag=el("span",word);tag.className="pill "+(j.outcome==="ended"?"good":j.outcome==="fault"?"bad":"warn");
      box.append(el("strong",name),tag,el("p",[j.sent_unix?clock(j.sent_unix):"",j.duration_s!==null?"took "+ago(j.duration_s):"",
        j.thickness_mm!==null?j.thickness_mm+" mm":"",j.kind==="outline"?"laser off":j.peak_power_pct!==null?"up to "+num(j.peak_power_pct)+"%":""].filter(Boolean).join(" · ")));
      const controls=el("div","");controls.className="controls";
      if(j.before_unix||j.after_unix)controls.append(button("Photos",()=>photos(j,name),"Photos of "+name));
      if(j.can_resend&&j.outcome){
        const b=button("Send again",()=>send("/api/live/jobs/"+j.id+"/resend","","Send “"+name+"” to the real laser again?"+
          (j.thickness_mm!==null&&j.thickness_mm!==state.thickness.mm?" Last time it used "+j.thickness_mm+" mm material.":"")),"Send "+name+" again");
        b.dataset.resend=j.id;b.disabled=!can("resend")||!!job();controls.append(b);
      }
      row.append(box,controls);return row;
    }));
  }
  function photos(j,name){
    put("lv-photos-title","Bed photos · "+name);
    $("lv-photos-list").replaceChildren(...[["before",j.before_unix,"Before"],["after",j.after_unix,"After"]].map(([which,unix,label])=>{
      const box=el("figure","");
      if(unix){const img=el("img","");img.alt=label+" the job “"+name+"”";img.src=bedView.jobUrl(j.id,which,heightOf(j));box.append(img);}
      box.append(el("figcaption",label+(unix?" · "+clock(unix):": no photo")));return box;
    }));
    $("lv-photos").showModal();
  }

  // ---------------------------------------------------------- maintenance
  function drawCare(){
    const hours=current?.hours,rows=[["Job hours",hours?.tube!=null?hours.tube+" h":"Unknown"],
      ["Laserbox service",current?.package||"Unknown"],["Motion controller",current?.versions?.motion_st407_app||"Unknown"],["Live driver",state.version]];
    const key=JSON.stringify(rows);
    if($("lv-care").dataset.key!==key){$("lv-care").dataset.key=key;entries($("lv-care"),rows);}
  }
  function drawSettings(s){
    settings=s;$("lv-notify").checked=s.notifications;
  }
  async function save(changes,message){
    try{drawSettings(await query("/api/live/settings",JSON.stringify(changes)));announce(message);}
    catch(e){announce(e.message);if(settings)drawSettings(settings);}
  }
  async function trend(){
    try{water=(await query("/api/live/trend")).water;}catch{return;}
    const svg=$("lv-water"),make=(tag,data,text)=>{const n=document.createElementNS("http://www.w3.org/2000/svg",tag);for(const k in data)n.setAttribute(k,data[k]);if(text)n.textContent=text;return n;};
    svg.toggleAttribute("hidden",water.length<2);
    if(!water.length)return put("lv-water-text","No readings yet. One is kept each minute while the driver runs.");
    const temps=water.map(w=>w[1]),low=Math.min(...temps),high=Math.max(...temps),last=water.at(-1);
    put("lv-water-text","Now "+last[1].toFixed(1)+" °C. Lowest "+low.toFixed(1)+", highest "+high.toFixed(1)+" °C since "+clock(water[0][0])+".");
    if(water.length<2)return;
    const t0=water[0][0],t1=last[0],floor=Math.floor(low-1),top=Math.ceil(high+1);
    const x=t=>44+(t-t0)/(t1-t0)*580,y=c=>140-(c-floor)/(top-floor)*120;
    // A gap in the readings stays a gap in the line.
    const d=water.map(([t,c],i)=>(i&&t-water[i-1][0]<300?"L":"M")+x(t).toFixed(1)+" "+y(c).toFixed(1)).join("");
    const dot=make("circle",{r:5,class:"dot",visibility:"hidden"}),tip=make("text",{y:14,class:"tip","text-anchor":"middle"});
    svg.replaceChildren(...[floor,top].flatMap(c=>[make("line",{x1:44,x2:624,y1:y(c),y2:y(c),class:"axis"}),make("text",{x:36,y:y(c)+4,"text-anchor":"end"},c+"°")]),
      make("text",{x:44,y:162},new Date(t0*1000).toLocaleTimeString([], {timeStyle:"short"})),make("text",{x:624,y:162,"text-anchor":"end"},new Date(t1*1000).toLocaleTimeString([], {timeStyle:"short"})),
      make("path",{d,class:"trend"}),dot,tip);
    svg.onpointermove=e=>{
      const box=svg.getBoundingClientRect(),t=t0+((e.clientX-box.left)/box.width*640-44)/580*(t1-t0);
      const near=water.reduce((a,b)=>Math.abs(b[0]-t)<Math.abs(a[0]-t)?b:a);
      dot.setAttribute("cx",x(near[0]));dot.setAttribute("cy",y(near[1]));dot.setAttribute("visibility","visible");
      tip.setAttribute("x",Math.min(560,Math.max(110,x(near[0]))));tip.textContent=near[1].toFixed(1)+" °C at "+new Date(near[0]*1000).toLocaleTimeString([], {timeStyle:"short"});
    };
    svg.onpointerleave=()=>{dot.setAttribute("visibility","hidden");tip.textContent="";};
  }
  function show(visible){
    shown=visible;
    document.body.dataset.mode=visible?"live":"preview";
    if(session?.simulated){
      document.title="SIMULATION · Laserbox dashboard";
      put("mode-name","SIMULATION");
      put("mode-text","This dashboard uses a simulated Laserbox. No physical machine is connected.");
      put("badge-text","Simulator");
      if(!visible){clearTimeout(bedTimer);bedKey="";}
      if(state)poll();
      return;
    }
    document.title=(visible?"LIVE · ":"")+"Laserbox dashboard";
    put("mode-name",visible?"LIVE · REAL LASER":"PREVIEW");
    put("mode-text",visible?"Buttons in this view control the real machine.":"Nothing in this view moves the laser.");
    put("badge-text",visible?"Real machine":"Local preview");
    if(!visible){clearTimeout(bedTimer);bedKey="";}
    if(state)poll();
  }
  async function init(){
    $("lv-stop").onclick=$("strip-stop").onclick=stop;
    $("lv-pause").onclick=()=>{alarm("");act({action:"pause"});};
    $("strip-open").onclick=()=>panel("live");
    $("lv-arm").onclick=()=>{
      if(confirm("Allow this computer to start the waiting job for a short time?\n\nOnly do this while you stand at the Laserbox and watch it the whole time. Leaving this page withdraws the permission."))act({action:"arm_start"});
    };
    $("lv-disarm").onclick=()=>act({action:"disarm_start"});
    $("lv-go").onclick=()=>{const j=job();if(j)act({action:"start",job:j.id});};
    // The driver never uses the last thickness by itself: a wrong height is a focus error or a collision.
    confirmLast=button("Confirm the thickness",()=>setThickness(state.thickness.last_mm,"set"));
    confirmLast.id="lv-confirm";confirmLast.hidden=true;
    $("lv-thickness").parentElement.after(confirmLast);
    $("lv-set").onclick=()=>setThickness($("lv-mm").valueAsNumber,"set");
    $("lv-mm").onkeydown=e=>{if(e.key==="Enter"&&!$("lv-set").disabled)$("lv-set").click();};
    $("lv-measure").onclick=()=>{if(confirm("Measure the material now? The head moves to the middle of the bed. Put the material there and keep hands out of the machine."))act({action:"measure"});};
    $("lv-allow").onclick=async()=>{
      if(!confirm("Is the lid closed and the bed clear?\n\nNothing may be taller than the material. The machine cannot check this. Stay at the Laserbox. Leaving this page switches moving off."))return;
      moveAsked=Date.now();
      if(!await act({action:"allow_move"}))moveAsked=0;
    };
    $("lv-end").onclick=()=>{moveAsked=0;act({action:"end_move"});};
    $("lv-home").onclick=()=>{if(confirm("Move the head to its home corner? The laser stays off."))act({action:"home"});};
    for(const b of document.querySelectorAll("[data-jog]"))b.onclick=()=>{
      const [dx,dy]=b.dataset.jog.split(",").map(n=>n*Number($("lv-step").value));act({action:"jog",dx,dy},true);
    };
    $("lv-preset").onchange=choosePreset;
    $("lv-outline").onchange=drawLines;
    $("lv-start").querySelector("h3").id="lv-start-title";
    bed=bedView($("lv-bed"),$("lv-bed-empty"));
    $("lv-file").onchange=e=>{const f=e.target.files[0];e.target.value="";sendFile(f);};
    const drop=$("lv-drop");
    $("live").addEventListener("dragover",e=>{e.preventDefault();drop.classList.add("over");});
    $("live").addEventListener("dragleave",()=>drop.classList.remove("over"));
    $("live").addEventListener("drop",e=>{e.preventDefault();drop.classList.remove("over");
      if(e.dataTransfer.files.length!==1)return announce("Drop one G-code file.");sendFile(e.dataTransfer.files[0]);});
    $("lv-photos-close").onclick=()=>$("lv-photos").close();
    $("lv-notify").onchange=()=>save({notifications:$("lv-notify").checked},$("lv-notify").checked?"Notifications are on.":"Notifications are off.");
    $("lv-water").closest("details").ontoggle=e=>{if(e.target.open)trend();};
    setInterval(()=>{if(shown&&!document.hidden&&running()&&$("lv-water").closest("details").open)trend();},60000);
    document.addEventListener("visibilitychange",()=>{if(!document.hidden)poll();});
    try{
      ({materials:presets,note:presetNote}=await query("/api/live/materials"));
      for(const p of presets){const o=el("option",p.name+", "+p.thickness_mm+" mm");o.value=p.id;$("lv-preset").append(o);}
      $("lv-preset-label").hidden=!presets.length;
    }catch{$("lv-preset-label").hidden=true;}
    await poll();
    if(running()&&!location.hash&&view==="camera")panel("live");
  }
  return {init,show};
})();
