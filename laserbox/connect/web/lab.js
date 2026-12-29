"use strict";
// All geometry is local to one nominal coordinate space. Placement never
// changes the LightBurn project, the stock import, or a machine setting.
const lab = (() => {
  const mm = (n,d=3) => Number.isFinite(n) ? Number(n.toFixed(d))+" mm" : "—";
  const fmt = (n,suffix="",d=3) => Number.isFinite(n) ? Number(n.toFixed(d))+suffix : "—";
  const heading = (target,title,warning=false) => {
    target.hidden=false;
    target.classList.toggle("review",warning);
    target.replaceChildren(el("strong",title));
  };
  const detail = (target,data) => {
    const rows=el("div","");
    entries(rows,data);target.append(rows);
  };
  const notes = (target,list) => { for(const message of list)target.append(el("p",message)); };
  function receipt(stream){
    const node=$("stream-receipt");
    node.hidden=!stream;
    if(!stream)return;
    const label={
      playing:"Playing locally", played:"Finished local playback", cancelled:"Cancelled",
      disconnected:"Disconnected before playback ended", rejected:"Rejected",
      lid_event:"Held for lid review", skipped:"Captured without playback",
      captured:"Captured locally", received:"Received locally", jog:"Virtual jog"
    };
    const issue=!["played","playing","captured","received","jog"].includes(stream.outcome);
    node.classList.toggle("review",issue);
    node.textContent="LightBurn stream"+(Number.isInteger(stream.revision)?" #"+stream.revision:"")+
      " · "+(label[stream.outcome]||"Outcome unknown")+". Local preview.";
  }

  // All three toolpath canvases share this transform. Keep strokes and the
  // playback cursor legible regardless of the zoom level.
  function viewport(){
    const bounds=job?.powered_bounds;
    if(!bounds || !$("zoom-art").checked)return {scale:3,x:0,y:0};
    const [l,t,r,b]=bounds;
    const scale=Math.min(1500/Math.max(10,(r-l)*1.18),900/Math.max(6,(b-t)*1.18));
    return {scale,x:750-(l+r)*scale/2,y:450-(t+b)*scale/2};
  }
  let heatData=null, heatShown=false, heatSeq=0;
  function paintHeat(){
    const c=$("heat").getContext("2d");
    c.clearRect(0,0,1500,900);
    if(!heatShown||!heatData||heatData.revision!==job?.revision)return;
    const {scale,x,y}=viewport(), step=heatData.cell_mm*scale;
    heatData.intensity.forEach((level,i)=>{
      if(!level)return;
      const amount=level/255;
      c.fillStyle="hsla("+Math.round(52*(1-amount))+",100%,60%,"+(.13+.58*amount)+")";
      c.fillRect(x+(i%heatData.cols)*step,y+Math.floor(i/heatData.cols)*step,step,step);
    });
  }
  function changeExposure(show){
    heatShown=show;
    $("heat-toggle").textContent=show?"Hide map":"Show map";
    $("heat-save").hidden=!heatData;
    $("heat-result").hidden=!show;
    paintHeat();
  }
  function jobChanged(){
    heatSeq++;heatData=null;
    $("heat-toggle").disabled=false;
    $("heat-result").replaceChildren();
    changeExposure(false);
    $("exposure-panel").hidden=!(job?.program_end && job.handoff && job.powered_bounds);
    $("zoom-art").disabled=!job?.powered_bounds||!!job.errors.length;
    if($("zoom-art").disabled)$("zoom-art").checked=false;
  }
  async function toggleHeat(){
    if(heatData)return changeExposure(!heatShown);
    if(!job?.handoff)return;
    const n=++heatSeq, revision=job.revision, target=$("heat-result");
    $("heat-toggle").disabled=true;$("heat-toggle").textContent="Calculating…";
    try{
      const r=await query("/api/exposure",JSON.stringify({revision}),24000);
      if(n!==heatSeq||revision!==job?.revision||r.revision!==revision)return;
      heatData=r;
      heading(target,"Peak cell · "+fmt(r.peak_weighted_s," weighted s",5));
      detail(target,[["Requested total",fmt(r.weighted_s," weighted s",5)],
        ["Time on marked paths",fmt(r.marked_s," s")],["Cells with marks",r.active_cells],
        ["Multiple segments",r.multi_segment_cells+" cells"],["Exact retraces",r.repeat_segments+" segments"]]);
      notes(target,["Pale yellow indicates less requested exposure. Red indicates more. Top cell centres in nominal millimetres from the top left appear below."]);
      if(r.high_cells.length)detail(target,r.high_cells.slice(0,4).map(c=>["X "+c.x+" · Y "+c.y,fmt(c.weighted_s," weighted s",5)]));
      notes(target,r.limits);
      changeExposure(true);
    }catch(e){
      if(n===heatSeq){heading(target,e.message,true);$("heat-toggle").textContent="Try again";}
    }finally{if(n===heatSeq)$("heat-toggle").disabled=false;}
  }

  // The outline belongs to one frozen stock image, height and preview revision.
  let cut=null;
  const cutHelp="Placement uses the drawing’s rectangular bounds and the chosen margin in this preview.";
  function cutReady(){
    const h=job?.handoff;
    return !!(h?.fits&&h.width>0&&h.height>0&&job.program_end&&current?.online&&!current.lidAlert&&
      current.state==="P_IDLE"&&$("flat").checked&&lastImage?.naturalWidth===1960&&lastImage.naturalHeight===1160);
  }
  function cutValid(){
    return !!(cut&&cutReady()&&frozen&&lastImage===cut.image&&job.revision===cut.revision&&flatSource()===cut.source);
  }
  function cutUI(message){
    const active=!!cut, n=cut?.allowed.length||0, m=cut?.excluded.length||0;
    $("outline").disabled=active||!cutReady();
    $("outline").textContent=active?"Drawing outline":frozen?"Start outline":"Freeze and outline";
    $("keepout").disabled=!active||n<3||m>=48||cut.mode==="exclusion";
    $("fit-cut").disabled=!active||n<3||cut.mode==="exclusion";
    $("end-cut").disabled=!active;
    $("undo-cut").disabled=!active||(!n&&cut.mode==="outline");
    $("center").disabled=active||!$("overlay").checked;
    $("overlay").disabled=active||!job?.handoff?.fits;
    if(!active){$("offcut-result").textContent=message||cutHelp;return;}
    let next=cut.mode==="outline"?"Click around the material in order.":cut.mode==="exclusion"?
      (cut.first?"Select the opposite corner.":"Select one corner of the exclusion."):"Click inside to check another centre.";
    $("offcut-result").textContent=n+(n===1?" vertex":" vertices")+" · "+m+(m===1?" exclusion. ":" exclusions. ")+(message||next);
  }
  function abandonCut(message){
    if(cut){
      cut=null;
      center=[245,145];$("overlay").checked=false;
      invalidateInspection();
    }
    cutUI(message);
  }
  function refreshCut(){
    if(cut&&!cutValid())abandonCut("The camera or drawing changed. Outline the new image.");
    if(!cut)cutUI();
  }
  function cutOptions(){
    return {allowed:cut.allowed,excluded:cut.excluded,width:job.handoff.width,height:job.handoff.height,
      margin:$("margin").validity.valid?$("margin").valueAsNumber:NaN};
  }
  function changedCut(message){
    cut.placement=null;
    center=[245,145];$("overlay").checked=false;
    invalidateInspection();layoutHint();cutUI(message);renderImage();
  }
  function place(point){
    if(!cutValid())return;
    const opts=cutOptions();
    const proposed=point?{ok:true,center:point}:LaserboxOffcuts.suggest(opts);
    const match=proposed.ok?LaserboxOffcuts.verify(opts,proposed.center):proposed;
    if(!match.ok)return changedCut(match.reason);
    cut.placement=match;cut.mode="verify";center=match.center;
    $("overlay").checked=true;
    invalidateInspection();layoutHint();
    cutUI("Preview centre "+center.map(n=>n.toFixed(2)).join(", ")+" mm with "+fmt(match.margin," mm")+
      " margin. Click to check another centre.");
    renderImage();
  }
  function cutPoint([x,y]){
    if(!cut)return false;
    if(!cutValid()){abandonCut();layoutHint();renderImage();return true;}
    const p=[x/4,y/4];
    if(cut.mode==="verify")place(p);
    else if(cut.mode==="exclusion"){
      if(!cut.first)cut.first=p;
      else{
        const [a,b]=cut.first,[u,v]=p;
        if(a===u||b===v){cutUI("Use a rectangle with nonzero width and height.");return true;}
        cut.excluded.push([Math.min(a,u),Math.min(b,v),Math.max(a,u),Math.max(b,v)]);
        cut.first=null;cut.mode="verify";
      }
      changedCut();
    }else if(cut.allowed.length>=48)cutUI("At most 48 vertices. Undo the last point or find a placement.");
    else{cut.allowed.push(p);changedCut();}
    return true;
  }
  function paintCut(){
    if(!cutValid())return;
    ctx.save();ctx.scale(4,4);
    const point=([x,y],colour)=>{
      ctx.fillStyle=colour;ctx.beginPath();ctx.arc(x,y,1.9,0,Math.PI*2);ctx.fill();
      ctx.lineWidth=.5;ctx.strokeStyle="#10272a";ctx.stroke();
    };
    const rect=(box,colour,fill)=>{
      const [x,y,u,v]=box;
      if(fill){ctx.fillStyle=fill;ctx.fillRect(x,y,u-x,v-y);}
      ctx.strokeStyle=colour;ctx.lineWidth=1.2;ctx.strokeRect(x,y,u-x,v-y);
    };
    ctx.beginPath();
    cut.allowed.forEach(([x,y],i)=>i?ctx.lineTo(x,y):ctx.moveTo(x,y));
    if(cut.allowed.length>2)ctx.closePath();
    ctx.fillStyle="rgba(54,209,199,.14)";ctx.fill();
    ctx.lineWidth=2.3;ctx.strokeStyle="rgba(0,28,39,.76)";ctx.stroke();
    ctx.lineWidth=1;ctx.strokeStyle="#74f4ff";ctx.stroke();
    for(const p of cut.allowed)point(p,"#b4fff5");
    for(const box of cut.excluded)rect(box,"#a3222e","rgba(244,59,44,.35)");
    if(cut.first)point(cut.first,"#ff3e40");
    if(cut.placement){
      ctx.setLineDash([3,2]);rect(cut.placement.padded,"#213644");ctx.setLineDash([]);
    }
    ctx.restore();
  }
  function initCut(){
    $("outline").onclick=()=>{
      if(!cutReady())return announce("Use a fresh stock view and a completed drawing with width and height.");
      if(!frozen)$("freeze").click();
      if(!frozen)return;
      cut={image:lastImage,revision:job.revision,source:flatSource(),allowed:[],excluded:[],mode:"outline",first:null};
      changedCut();
    };
    $("keepout").onclick=()=>{if(cutValid()){cut.mode="exclusion";cut.first=null;changedCut();}};
    $("undo-cut").onclick=()=>{
      if(!cutValid())return;
      if(cut.first)cut.first=null;
      else if(cut.mode==="exclusion")cut.mode=cut.excluded.length?"verify":"outline";
      else if(cut.excluded.length){cut.excluded.pop();cut.mode=cut.excluded.length?"verify":"outline";}
      else {cut.mode="outline";cut.allowed.pop();}
      changedCut();
    };
    $("end-cut").onclick=()=>{abandonCut();layoutHint();renderImage();};
    $("margin").oninput=()=>{if(cutValid())changedCut();};
    $("fit-cut").onclick=()=>place(null);
    $("offcuts").ontoggle=()=>{
      if(!$("offcuts").open&&cut){abandonCut();layoutHint();renderImage();}
      refreshCut();
    };
    refreshCut();
  }

  const methods={
    scanning_offset:{
      fields:["speed_mm_s","separation_mm"],
      columns:"Speed (mm/s), signed forward minus reverse separation (mm)",
      how:"Measure at least three pairs per speed along a consistent, signed axis. The estimate is half the separation. It depends on your direction convention.",
      sample:"50, 0.06\n50, 0.05\n50, 0.07\n100, 0.14\n100, 0.12\n100, 0.13"
    },
    geometry:{
      fields:["nominal_hole_mm","measured_hole_mm","nominal_outside_mm","measured_outside_mm"],
      columns:"Design hole, measured hole, design outside, measured outside (all in mm)",
      how:"Use at least three uncompensated hole and outside pairs from the same axis and process. Measure widths across opposite edges. Analyze X and Y separately.",
      sample:"20, 20.18, 40, 39.88\n20, 20.19, 40, 39.87\n20, 20.17, 40, 39.89"
    }
  };
  let method="scanning_offset", measurement=null, measureSeq=0;
  const drafts={scanning_offset:{text:"",example:false},geometry:{text:"",example:false}};
  function invalidateMeasure(){
    ++measureSeq;measurement=null;
    $("measure-submit").disabled=false;
    $("measure-report").hidden=$("save-measurements").hidden=true;
    const draft=drafts[method];
    $("measure-origin").textContent=draft.example?"Includes sample data. Clear the table before entering real measurements.":
      "Separate columns with commas, tabs or spaces. Use decimal points and one reading per line. Up to 256 rows.";
    $("measure-origin").classList.toggle("sample",draft.example);
  }
  function changeMeasure(name){
    method=name;
    $("scan-mode").setAttribute("aria-pressed",String(name==="scanning_offset"));
    $("shape-mode").setAttribute("aria-pressed",String(name==="geometry"));
    $("measure-input").value=drafts[name].text;
    $("measure-input").placeholder=methods[name].fields.join(", ");
    $("measure-how").textContent=methods[name].how;
    $("measure-label").textContent=methods[name].columns;
    invalidateMeasure();
  }
  function readings(){
    const fields=methods[method].fields;
    const lines=$("measure-input").value.trim().split(/\r?\n/);
    if(lines.length>257)throw Error("Use at most 256 measurement rows.");
    const rows=[];
    for(let i=0;i<lines.length;i++){
      const line=lines[i].trim();if(!line)continue;
      const values=line.includes(",")?line.split(",").map(s=>s.trim()):line.split(/\s+/);
      if(!i&&values.join(",")===fields.join(","))continue;
      if(values.length!==fields.length||values.some(s=>!/^[-+]?(?:\d+\.?\d*|\.\d+)$/.test(s)||!Number.isFinite(Number(s))))
        throw Error("Line "+(i+1)+" needs "+fields.length+" decimal numbers in the order shown.");
      rows.push(Object.fromEntries(fields.map((key,j)=>[key,Number(values[j])])));
    }
    if(!rows.length)throw Error("Enter your measurements or try the labelled sample data.");
    return {mode:method,measurements:rows};
  }
  async function analyze(){
    invalidateMeasure();
    const run=measureSeq,target=$("measure-report"),sample=drafts[method].example;
    $("measure-submit").disabled=true;
    try{
      const batch=readings();
      const r=await query("/api/quality",JSON.stringify(batch));
      if(run!==measureSeq)return;
      measurement={...r,input:batch.measurements,includes_sample_data:sample};
      const a=r.summary;
      heading(target,(sample?"Sample · ":"")+r.sample_count+" readings · "+(r.insufficient_data?"Review the samples":"Repeat statistics"),r.insufficient_data||sample);
      if(a.by_speed){
        for(const row of a.by_speed)detail(target,[
          [fmt(row.speed_mm_s," mm/s")+" × "+row.sample_count,mm(row.offset_mm,5)+" signed offset"],
          ["Spread · sample SD",mm(row.spread_mm,5)+" · "+mm(row.uncertainty_mm,5)]]);
      }else detail(target,[["Full kerf",mm(a.kerf_mm,5)],["Scale error",fmt(a.scale_error_pct,"%",5)],
                           ["Kerf sample SD",mm(a.kerf_uncertainty_mm,5)],["Scale sample SD",fmt(a.scale_uncertainty_pct,"%",5)]]);
      notes(target,r.findings);
      $("save-measurements").hidden=false;
    }catch(e){if(run===measureSeq)heading(target,e.message,true);}
    finally{if(run===measureSeq)$("measure-submit").disabled=false;}
  }
  function initMeasure(){
    $("scan-mode").onclick=()=>changeMeasure("scanning_offset");
    $("shape-mode").onclick=()=>changeMeasure("geometry");
    $("measure-input").oninput=e=>{
      drafts[method].text=e.target.value;
      if(!e.target.value.trim())drafts[method].example=false;
      invalidateMeasure();
    };
    $("measure-clear").onclick=()=>{drafts[method]={text:"",example:false};changeMeasure(method);};
    $("measure-example").onclick=()=>{
      if(drafts[method].text.trim()&&!confirm("Replace this table with synthetic sample data?"))return;
      drafts[method]={text:methods[method].sample,example:true};changeMeasure(method);
    };
    $("measure-submit").onclick=analyze;
    $("save-measurements").onclick=()=>{if(measurement)saveJson("Laserbox-"+(measurement.includes_sample_data?"sample-":"")+method+".json",measurement);};
    changeMeasure(method);
  }

  async function inspectLightBurn(){
    const target=$("lb-detail"),button=$("more-lb");
    button.disabled=true;heading(target,"Reading the preview profile…");
    try{
      const d=await query("/api/lightburn/details","",16000);
      const pos=d.virtual_position_mm;
      heading(target,"LightBurn snapshot · "+new Date().toLocaleTimeString());
      detail(target,[["Stream state",d.stream_state],["Virtual XY",pos?pos.map(n=>mm(n)).join(" · "):"—"],
        ["Jog step",mm(d.xy_step_mm)],["Jog speed",fmt(d.xy_rate_mm_s," mm/s")],
        ["Feed · power override",fmt(d.speed_pct,"%")+" · "+fmt(d.power_pct,"%")],
        ["Layer slots",d.layer_slots],["Saved positions",d.saved_positions],["Material entries",d.material_entries]]);
      notes(target,["These settings and coordinates belong to the preview profile."]);
    }catch(e){heading(target,e.message,true);}
    finally{button.disabled=false;}
  }
  let processReport=null, processSeq=0;
  function invalidateReport(){
    processSeq++;processReport=null;
    $("process-check").disabled=!job?.program_end;
    $("process-check").textContent="Review job settings";
    $("process-report").hidden=$("process-save").hidden=true;
  }
  async function processReview(){
    if(!job?.program_end)return;
    invalidateReport();
    const n=processSeq,revision=job.revision,target=$("process-report"),button=$("process-check");
    button.disabled=true;button.textContent="Comparing settings…";
    try{
      const r=await query("/api/process-review",JSON.stringify({revision,center}),16000);
      if(processSeq!==n||r.revision!==job?.revision)return;
      processReport=r;
      const state=r.layer_comparison;
      const summary={consistent:"Same numeric requests",different:"Different requests",ambiguous:"No unique numeric match",unavailable:"Profile unavailable"};
      const pair=a=>a.map(s=>fmt(s,"",3)).join(", ")+" mm";
      heading(target,"Preview #"+revision+" · "+r.moves+" moves · "+r.group_count+(r.group_count===1?" setting":" settings"),
        state.status==="different"||!r.editor_marked_bounds_fit||!!r.ordered_translation.unavailable||r.continuous_changes>0);
      detail(target,[
        ["Current LightBurn layer",summary[state.status]],["Nominal duration",fmt(r.nominal_s," s")],
        ["On marked paths",fmt(r.marked_s," s")],["Marked size",r.marked_size_mm.map(n=>fmt(n)).join(" × ")+" mm"],
        ["LightBurn centre",pair(r.source_center_mm)],["Proposed editor centre",pair(r.editor_center_mm)],
        ["Shift after stock import",pair(r.editor_shift_from_default_mm)],
        ["Settings changes",r.settings_changes+" · "+r.continuous_changes+" within marks"]]);
      for(const [i,g] of r.groups.slice(0,8).entries()){
        target.append(el("p",(i+1)+". "+fmt(g.request_mm_s," mm/s",4)+" · "+fmt(g.request_pct,"%")+
          " "+g.mode+" · "+fmt(g.marked_mm," mm")+" across "+g.strokes+(g.strokes===1?" segment":" segments")));
      }
      if(r.group_count>8)target.append(el("p","Showing the first 8 settings. The saved report lists up to 32."));
      notes(target,["The layer reading is a snapshot. Matching numbers cannot identify a drawing. Times assume constant feed and 8,000 mm/min travel.",...r.findings]);
      $("process-save").hidden=false;
    }catch(e){if(processSeq===n)heading(target,e.message,true);}
    finally{if(processSeq===n){button.disabled=false;button.textContent="Review job settings";}}
  }
  function init(){
    $("process-check").onclick=processReview;
    $("process-save").onclick=()=>{if(processReport)saveJson("Laserbox-job-review.json",processReport);};
    $("zoom-art").onchange=()=>{drawPath();showPlayer(playerState);};
    $("heat-toggle").onclick=toggleHeat;
    $("heat-save").onclick=()=>{if(heatData)saveJson("Laserbox-requested-exposure.json",heatData);};
    $("more-lb").onclick=inspectLightBurn;
    initCut();initMeasure();jobChanged();
  }
  return Object.freeze({init,viewport,paintHeat,jobChanged,receipt,abandonCut,cutPoint,paintCut,refreshCut,invalidateReport});
})();
