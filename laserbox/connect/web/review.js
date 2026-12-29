"use strict";
// On-demand local analyses. Every result is bound to its source revision.
// Uploaded check sheets stay in memory and are never treated as bed coordinates.
const reviewLab=(()=>{
  const fmt=(v,unit="",digits=3)=>Number.isFinite(v)?Number(v.toFixed(digits))+unit:"—";
  const title=(id,text,warning=false)=>{
    const target=$(id);target.hidden=false;target.classList.toggle("review",warning);
    target.replaceChildren(el("strong",text));return target;
  };
  const values=(target,list)=>{
    const body=el("div","");entries(body,list);target.append(body);
  };
  const notes=(target,lines)=>{for(const line of lines)target.append(el("p",line));};
  const mm=(x)=>fmt(x," mm",4);
  let seq=0,hull=null,frameSeq=0;
  function clearHull(){hull=null;frameSeq++;$("frame-stats").hidden=true;}
  async function frame(){
    if(!job)return;
    const rev=job.revision,n=++frameSeq;
    $("play-hull").disabled=true;
    try{
      const d=await query("/api/frame",JSON.stringify({revision:rev,kind:"hull"}));
      if(job?.revision!==rev||n!==frameSeq||d.revision!==rev)return;
      hull=d;
      $("frame-stats").textContent=d.vertices+" vertices · "+mm(d.perimeter_mm)+" around the artwork · "+
        mm(d.total_mm)+" with virtual approach and return. Simulated clearance to the four workspace edges (left, top, right, bottom) "+
        d.slack_mm.map(v=>fmt(v)).join(", ")+" mm.";
      $("frame-stats").hidden=false;
      await playerAction("hull",{revision:rev});
    }catch(e){if(n===frameSeq)announce(e.message);}
    finally{if(n===frameSeq)showPlayer(playerState);}
  }
  function drawHull(c,revision){
    if(hull?.revision!==revision)return;
    const {scale,x,y}=lab.viewport();
    c.save();c.strokeStyle="#93d7ff";c.lineWidth=4;c.setLineDash([12,8]);c.beginPath();
    hull.xy.forEach(([u,v],i)=>{if(i)c.lineTo(x+u*scale,y+v*scale);else c.moveTo(x+u*scale,y+v*scale);});
    c.stroke();c.restore();
  }

  let sweepReport=null,sweepSeq=0;
  function resetSweep(){
    sweepReport=null;sweepSeq++;
    $("sweep-report").hidden=$("save-sweep").hidden=true;
    const ok=job?.program_end&&job.handoff&&!job.arcs&&
      (!job.stream_outcome||["played","captured"].includes(job.stream_outcome));
    $("sweep").disabled=!ok;
    $("sweep-source").textContent=ok?"Preview #"+job.revision+" · "+job.segment_count+" moves · "+
      $("acceleration").value+" mm/s² · "+$("jerk").value+" mm/s³.":
      "Choose a completed absolute drawing with straight segments and marked paths. Arc chords are excluded.";
  }
  async function compareTimes(){
    if(!job)return;
    resetSweep();
    const id=sweepSeq;
    $("sweep").disabled=true;
    try{
      const d=await query("/api/sweep",JSON.stringify({revision:job.revision,
        acceleration:$("acceleration").valueAsNumber,jerk:$("jerk").valueAsNumber}),20000);
      if(sweepSeq!==id||job?.revision!==d.revision)return;
      sweepReport=d;
      const box=title("sweep-report",d.feed_segments+" feed moves · "+d.feed_runs+" straight runs · "+d.feed_change_joins+" planned feed changes");
      const section=el("div",""),table=el("table","");
      section.className="wide";
      const header=el("tr","");
      for(const name of ["Feed","Each move","Merged","Lookahead","Peak","At cap"])header.append(el("th",name));
      table.append(header);
      for(const row of d.rows){
        const tr=el("tr","");if(row.feed_pct===100)tr.className="baseline";
        for(const text of [row.feed_pct+"%",fmt(row.exact_stop_s," s"),fmt(row.merged_s," s"),fmt(row.lookahead_s," s"),
          fmt(row.peak_mm_s," mm/s",2),row.at_cap_runs+"/"+d.feed_runs])tr.append(el("td",text));
        table.append(tr);
      }
      section.append(table);box.append(section);
      const a=d.rows.find(r=>r.feed_pct===100),b=d.rows.find(r=>r.feed_pct===150);
      if(a&&b&&a.lookahead_s>0)notes(box,["A 50% higher feed request changes modelled lookahead time by "+
        fmt((b.lookahead_s/a.lookahead_s-1)*100,"%",2)+". Peak and cap counts refer to feed moves."]);
      for(const s of d.examples||[]){
        const r=s.rows.find(row=>row.feed_pct===100);
        if(r)notes(box,[s.kind[0].toUpperCase()+s.kind.slice(1)+" run · moves "+s.first_move+"–"+s.last_move+" · "+
          mm(s.length_mm)+" · peak "+fmt(r.peak_mm_s," mm/s",2)+" of "+fmt(s.request_mm_s," mm/s requested",2)+"."]);
      }
      notes(box,[...d.assumptions,...d.limits]);
      $("save-sweep").hidden=false;
    }catch(e){if(id===sweepSeq)title("sweep-report",e.message,true);}
    finally{if(id===sweepSeq)$("sweep").disabled=false;}
  }

  let stockSeq=0,observations=null;
  function resetStock(clear=false){
    stockSeq++;observations=null;
    $("stock-result").hidden=$("save-stock").hidden=true;
    $("stock-check").disabled=false;
    if(clear)for(const input of document.querySelectorAll("#stock-values input,#stock-values select"))input.value="";
  }
  async function compareStock(){
    resetStock();
    const id=stockSeq;
    if(!job)return;
    const observed={};
    for(const input of document.querySelectorAll("#stock-values input,#stock-values select")){
      if(!input.reportValidity())return;
      observed[input.id.slice(6)]=input.tagName==="SELECT"?input.value:input.valueAsNumber;
    }
    $("stock-check").disabled=true;
    try{
      const r=await query("/api/stock-review",JSON.stringify({revision:job.revision,observed,center}));
      if(id!==stockSeq||job?.revision!==r.revision)return;
      observations=r;
      const box=title("stock-result",r.issues.length?"Review "+r.issues.length+" differences or warnings":"Readings within display tolerances",!!r.issues.length);
      values(box,[["Size difference",r.size_delta_mm.map(mm).join(" × ")],
                  ["Centre difference",r.center_delta_mm.map(mm).join(", ")],
                  ["Inside editor",r.fits?"Yes":"No"],["Speed difference",fmt(r.speed_delta_mm_s," mm/s")]]);
      notes(box,[...r.issues,...r.notes]);
      $("save-stock").hidden=false;
    }catch(e){if(id===stockSeq)title("stock-result",e.message,true);}
    finally{if(id===stockSeq)$("stock-check").disabled=false;}
  }

  let proof=null;
  function resetProof(){
    proof=null;
    $("raster-panel").hidden=!job?.scans?.detected;
    $("proof-canvas").hidden=$("save-proof").hidden=true;
    $("proof-canvas").getContext("2d").clearRect(0,0,960,480);
    $("proof-note").textContent="";
    $("raster-generate").disabled=false;
  }
  async function raster(){
    if(!job)return;
    const version=++seq,revision=job.revision;
    resetProof();$("raster-generate").disabled=true;
    try{
      const r=await fetch("/api/raster-proof",{method:"POST",cache:"no-store",signal:AbortSignal.timeout(20000),
        headers:{"X-Laserbox-Session":session.session},body:JSON.stringify({revision})});
      if(!r.ok)throw Error((await r.json()).error||"Unable to reconstruct this scan.");
      const meta=JSON.parse(r.headers.get("X-Proof"));
      if(version!==seq||job?.revision!==revision||meta.revision!==revision)return;
      const blob=await r.blob(),bitmap=await createImageBitmap(blob);
      try{
        if(version!==seq||job?.revision!==revision)return;
        const canvas=$("proof-canvas"),c=canvas.getContext("2d");
        const [l,t,u,v]=meta.bounds,w=u-l,h=v-t,k=Math.min(936/w,456/h);
        c.fillStyle="#122c2d";c.fillRect(0,0,960,480);c.imageSmoothingEnabled=false;
        c.drawImage(bitmap,(960-w*k)/2,(480-h*k)/2,w*k,h*k);
        canvas.hidden=$("save-proof").hidden=false;
        proof=blob;
        $("proof-note").textContent=meta.width+" × "+meta.height+" samples over "+mm(w)+" × "+mm(h)+". "+
          "PNG sample pitch X "+mm(meta.pixel_mm[0])+" · Y "+mm(meta.pixel_mm[1])+". "+meta.interpretation;
      }finally{bitmap.close();}
    }catch(e){if(version===seq)$("proof-note").textContent=e.message;}
    finally{if(version===seq)$("raster-generate").disabled=false;}
  }

  let files=[],sheetSeq=0,comparison=null;
  function discardSummary(){
    sheetSeq++;comparison=null;
    $("compare-sheets").disabled=!files.length;
    $("sheet-results").hidden=$("save-sheets").hidden=true;
  }
  function displayFiles(){
    const list=$("sheet-list");list.replaceChildren();discardSummary();
    files.forEach((row,i)=>{
      const item=el("div",""),input=el("input",""),label=el("label","Surface height, mm");
      input.type="number";input.min="0";input.max="21";input.step="any";input.required=true;
      input.value=row.height;input.placeholder="0–21";
      input.oninput=()=>{row.height=input.value;discardSummary();};
      label.append(input);
      const btn=el("button","Remove");
      btn.onclick=()=>{files=files.filter(r=>r!==row);displayFiles();};
      item.append(el("span",(i+1)+". "+row.file.name),label,btn);list.append(item);
    });
  }
  async function sheets(){
    discardSummary();
    const n=sheetSeq,items=files.slice();
    if(!items.length)return;
    for(const input of $("sheet-list").querySelectorAll("input"))if(!input.reportValidity())return;
    $("compare-sheets").disabled=true;
    try{
      const batch=await Promise.all(items.map(async({file,height})=>{
        if(!height.trim())throw Error("Enter a height for every observation.");
        let record;
        try{record=JSON.parse(await file.text());}catch{throw Error("Use a sheet file saved from this dashboard.");}
        return {height_mm:Number(height),record};
      }));
      if(n!==sheetSeq)return;
      const r=await query("/api/sheet-review",JSON.stringify({sheets:batch}));
      if(n!==sheetSeq)return;
      comparison=r;
      const box=title("sheet-results",r.sheet_count+" distinct observations · "+r.check_count+" independent check points",!!r.exceeded_count);
      values(box,[["Max check error",mm(r.max_mm)],["RMS check error",mm(r.rms_mm)],["Max anchor error",mm(r.anchor_max_mm)],
        ["Outside tolerance",r.exceeded_count],["Exact copies excluded",r.duplicate_count]]);
      for(const group of r.by_height){
        const region=el("details","");
        region.append(el("summary",mm(group.height_mm)+" high · "+group.sheet_count+" observations · RMS "+mm(group.rms_mm)));
        values(region,[["Repeat scatter",group.repeat_sd_mm===null?"Unavailable":mm(group.repeat_sd_mm)],
          ["Raw sensor regions",group.by_region.length+" sampled · "+(9-group.by_region.length)+" unsampled"],
          ...group.by_region.map(cell=>[cell.region,cell.check_count+" checks · max "+mm(cell.max_mm)])]);
        box.append(region);
      }
      notes(box,r.findings);$("save-sheets").hidden=false;
    }catch(e){if(n===sheetSeq)title("sheet-results",e.message,true);}
    finally{if(n===sheetSeq)$("compare-sheets").disabled=false;}
  }
  function jobChanged(){
    seq++;clearHull();resetProof();resetSweep();resetStock(true);
  }
  function init(){
    $("play-hull").onclick=frame;
    $("sweep").onclick=compareTimes;
    $("save-sweep").onclick=()=>{if(sweepReport)saveJson("Laserbox-job-times.json",sweepReport);};
    for(const id of ["acceleration","jerk"])$(id).addEventListener("input",resetSweep);
    $("reset-motion").addEventListener("click",resetSweep);
    $("stock-check").onclick=compareStock;
    $("stock-values").oninput=()=>resetStock();
    $("save-stock").onclick=()=>{if(observations)saveJson("Laserbox-editor-review.json",observations);};
    $("raster-generate").onclick=raster;
    $("save-proof").onclick=()=>{
      if(proof){
        const a=el("a","");a.href=URL.createObjectURL(proof);a.download="Laserbox-scan-proof.png";a.click();
        setTimeout(()=>URL.revokeObjectURL(a.href),2000);
      }
    };
    $("sheet-files").onchange=e=>{
      const proposed=Array.from(e.target.files);e.target.value="";
      if(proposed.length+files.length>24||proposed.some(f=>!f.size||f.size>8192))
        return announce("Use up to 24 sheet files of at most 8 KiB each.");
      files=files.concat(proposed.map(file=>({file,height:""})));displayFiles();
    };
    $("reset-sheets").onclick=()=>{files=[];displayFiles();};
    $("compare-sheets").onclick=sheets;
    $("save-sheets").onclick=()=>{if(comparison)saveJson("Laserbox-sheet-summary.json",comparison);};
    jobChanged();
  }
  return Object.freeze({init,jobChanged,drawHull,clearHull,resetStock,resetSweep});
})();
