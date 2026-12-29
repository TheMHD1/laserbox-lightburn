"use strict";
/* Camera matching: one job of 20 crosses, one photo, one decision. Routes in laserbox/shop/web_align.py. */
shop.register({id:"align",title:"Camera matching",
  build(box){
    const k=shopKit,num=k.num;
    let plan=null,shot=null,range=null,saved=false,visible=true,timer=null,job=null;
    const top=k.open(box,"Match the camera to the laser",
      "The laser draws 20 small crosses on a scrap sheet. A photo then shows how far the camera is off, and the difference is corrected in all Shop tools. About 10 minutes.");

    // 1 ------------------------------------------------------------- the sheet
    const one=k.step(box,1,"Choose a flat scrap sheet");
    const material=k.select([["acrylic","Acrylic (tested)"],["card","Card or paper (setting not tried yet)"]]);
    const thick=k.number(3,0,20,.1),wide=k.number(300,100,490),high=k.number(200,80,290);
    const ready=k.button("Show where it goes",async()=>{
      const values={material:material.value};
      for(const [name,input] of [["thickness",thick],["width",wide],["height",high]])values[name]=input.valueAsNumber;
      plan=(await shop.call("align/plan",values)).plan;shot=null;saved=false;job=null;send.say("");take.say("");
      draw();two.focus();
    },true);
    one.body.append(k.p("Use the largest sheet you have, plain and light in colour. White 3 mm acrylic is best. It must lie flat and not rock."),
      k.fields(k.field("Material",material),k.field("Thickness, mm (measure it)",thick),k.field("Width, mm",wide),k.field("Height, mm",high)),ready);

    // 2 ------------------------------------------------------------- place and send
    const two=k.step(box,2,"Lay down the sheet and send the marks");
    const where=k.p("","sk-lead"),fire=k.p(""),bed=k.bed(two.body,"Where the sheet and its crosses go on the bed","Waiting for the camera.");
    two.body.prepend(where);
    const look=k.button("Refresh the camera picture",()=>live());
    const send=k.button("Send the marks to the laser",async say=>{
      const p=await shop.call("align/program",{plan:plan.id});
      await query("/api/live/action",JSON.stringify({action:"thickness",mm:p.thickness,source:"set"}),15000);
      const r=await query("/api/live/jobs?name="+encodeURIComponent(p.name),p.gcode,35000);
      plan=(await shop.call("align/sent",{plan:plan.id,job:r.job})).plan;job=null;
      draw();three.focus();watch();
      return "Sent to the Laserbox.";
    },true);
    two.body.append(look,fire,send);

    // 3 ------------------------------------------------------------- the button on the machine
    const three=k.step(box,3,"Press the button on the Laserbox");
    const state=k.p("","sk-lead");state.setAttribute("role","status");
    three.body.append(k.p("Close the lid, press the button on the machine and stay with it until it has finished. To cancel, use Stop on the Live laser page."),state);

    // 4 ------------------------------------------------------------- photo and result
    const four=k.step(box,4,"Take the photo");
    const keep=k.check("",true);
    const take=k.button("Take the photo and find the marks",async()=>{
      const r=await shop.call("align/photo",{plan:plan.id,keep_earlier:!keep.label.hidden&&keep.input.checked},60000);
      await photo.photo("align/picture",{photo:r.photo});
      shot=r;saved=false;draw();five.focus();
    },true);
    four.body.append(k.p("Do not touch the sheet. Keep the lid closed until the photo is taken."),keep.label,take);

    // 5 ------------------------------------------------------------- decide
    const five=k.step(box,5,"Check the result and save it");
    const verdict=k.p("","sk-lead"),facts=el("dl",""),photo=k.bed(five.body,"Photo with the marks that were found","No photo yet."),missed=el("div","");
    verdict.setAttribute("role","status");five.body.prepend(verdict,facts);
    const save=k.button("Save this matching",async()=>{
      const s=await shop.call("align/save",{photo:shot.photo});
      saved=true;range=s.thickness_range;top.beam(s.beam);save.enable(false);
      return "Saved. The other Shop tools use it from now on.";
    },true);
    const redo=k.small("Take another photo",()=>{four.focus();take.button.focus();});
    const row=el("div","");row.className="controls";row.append(redo);
    five.body.append(k.p("Green rings are marks that were used. Red dashed rings were left out."),missed,save,row,
      k.p("Do this again after the camera, the lid or the bed has been moved, and for material of another thickness."));

    const crosses=c=>{
      const [x,y]=plan.at,[w,h]=plan.sheet;
      k.stroke(c,[[x,y],[x+w,y],[x+w,y+h],[x,y+h]],"#116954",{closed:true,width:1.2});
      for(const m of plan.marks){
        const [u,v]=m.bed,r=m.size/2;
        k.stroke(c,[[u-r,v],[u+r,v]],"#d1006c");k.stroke(c,[[u,v-r],[u,v+r]],"#d1006c");
      }
      k.tag(c,"Top left corner: X "+num(x)+", Y "+num(y),x+62,Math.max(6,y-6));
    };
    async function live(){
      bed.over(crosses);
      try{await bed.load(plan.thickness);}
      catch(e){throw Error("No camera picture. "+e.message+" The drawing still shows the place.");}
    }
    function draw(){
      two.lock(plan?"":"Finish step 1 first.");
      three.lock(plan?.job?"":plan?"Send the marks first.":"Finish step 1 first.");
      four.lock(!plan?"Finish step 1 first.":!plan.job?"Send the marks first.":job?.phase?"Wait until the laser has finished.":"");
      five.lock(shot?"":"Take the photo first.");
      if(plan){
        k.put(where,plan.text);
        k.put(fire,"The laser draws lightly for about "+plan.seconds+" seconds, "+plan.power+" % power at "+plan.speed+" mm/s"+
          (plan.tried?".":". This setting has not been tried on this machine. Watch the first cross and stop if it burns through.")+
          " Sending does not start it.");
        const other=range&&(plan.thickness<range[0]-.05||plan.thickness>range[1]+.05);
        keep.label.hidden=!other;
        if(other)keep.label.lastChild.textContent="Also keep the saved matching for "+(range[0]===range[1]?range[0]:range[0]+" to "+range[1])+
          " mm. Untick this if the camera, lid or bed was moved since then.";
      }
      if(shot)result();
      machine();
    }
    function result(){
      const r=shot;
      photo.over(c=>{for(const m of r.marks){const [x,y]=m.reason?m.photo||m.bed:m.photo;k.ring(c,x,y,8,m.reason?"#c0271b":"#0b8a5f",m.reason?[2.5,2]:[]);if(m.reason)k.tag(c,m.name,x,y-12,"#8f1d14");}});
      facts.replaceChildren();facts.hidden=!r.ok;
      const area=r.area&&"X "+num(r.area[0],0)+" to "+num(r.area[2],0)+", Y "+num(r.area[1],0)+" to "+num(r.area[3],0)+" mm";
      if(r.ok){
        for(const [name,text] of [["Marks found",r.found+" of "+r.marks.length],["Error without matching",num(r.error.before,2)+" mm"],
          ["Error to expect with it",num(r.error.typical,2)+" mm"],["Worst mark",num(r.error.worst,2)+" mm"],["Works inside",area]])
          facts.append(el("dt",name),el("dd",text));
      }
      verdict.className="sk-lead "+(r.ok&&r.good?"sk-good":r.ok?"sk-warn":"sk-bad");
      k.put(verdict,!r.ok?"This photo cannot be used. "+r.reason:
        r.good?"Good. The camera can be corrected to about "+num(r.error.typical,2)+" mm.":
        "Usable, but weaker than it should be: about "+num(r.error.typical,2)+" mm. Check that the sheet lies flat and the thickness is right, then take another photo.");
      const bad={};
      for(const m of r.marks)if(m.reason)(bad[m.reason]??=[]).push(m.name);
      missed.replaceChildren(...r.notes.map(t=>k.p(t,"sk-warn")),
        ...(Object.keys(bad).length?[k.p("Left out:","sk-why"),k.list(Object.entries(bad).map(([why,names])=>names.sort().join(", ")+": "+why))]:[]),
        ...(r.ok?[k.p(r.height_text)]:[]));
      save.hidden=!r.ok;save.enable(!saved);if(!saved)save.say("");
    }
    function machine(){
      k.put(state,!plan?.job?"":!job?"The Laserbox did not report this job. If the crosses are on the sheet, go on with the photo.":
        job.phase?{sending:"Uploading.",preparing:"Preparing.",waiting:"Ready. Press the button on the Laserbox.",running:"Running. Stay with the machine.",
          paused:"Paused. Press the button on the Laserbox to continue."}[job.phase]||"Working.":
        job.outcome==="ended"?"Finished. Go on with the photo.":(job.message||"The job did not finish.")+" If crosses are missing, start again at step 1.");
    }
    async function watch(){
      clearTimeout(timer);
      if(!plan?.job||!visible)return;
      const id=plan.job;let next=null;
      try{const s=await query("/api/live/state");next=[s.job,s.last_job].find(j=>j&&j.id===id)||null;}catch{/* Shown as not reported. */}
      if(id!==plan?.job)return;
      const before=job?.phase;job=next;
      if((before||null)!==(job?.phase||null))draw();else machine();
      if(visible&&(!job||job.phase))timer=setTimeout(watch,2000);
    }
    this.show=now=>{visible=now;if(now)watch();else clearTimeout(timer);};
    draw();
    shop.call("align/status").then(s=>{
      range=s.thickness_range;top.beam(s.beam);
      if(!s.ready)ready.enable(false),ready.say("This needs the installed program, because it saves files.","sk-bad");
      if(s.plan&&!plan){
        plan=s.plan;material.value=plan.material;thick.value=plan.thickness;wide.value=plan.sheet[0];high.value=plan.sheet[1];
        draw();watch();
        if(plan)live().catch(e=>look.say(e.message,"sk-bad"));
      }
    }).catch(e=>ready.say(e.message,"sk-bad"));
    const first=ready.button.onclick;
    ready.button.onclick=async()=>{const old=plan;await first();if(plan!==old)live().catch(e=>look.say(e.message,"sk-bad"));};
  }});
