"use strict";
/* A pen drawing on paper becomes lines for LightBurn. Routes in laserbox/shop/web_trace.py. */
shop.register({id:"trace",title:"Trace a drawing",
  build(box){
    const k=shopKit,num=k.num;
    let shot=null,area=null,first=null,found=null,done=null;
    const top=k.open(box,"Trace a drawing",
      "Draw on white paper with a dark pen, lay it on the bed, and turn it into lines that the laser can follow. Nothing here starts the laser.");

    // 1 ------------------------------------------------------------- photo
    const one=k.step(box,1,"Lay the paper on the bed");
    const high=k.number(0,0,20,.1);
    const take=k.button("Take the photo",async()=>{
      shot=found=done=null;draw();                                     // nothing can be clicked on the old photo
      const r=await shop.call("trace/photo",{thickness:high.valueAsNumber});
      await bed.photo("trace/picture",{photo:r.photo});
      shot=r;area=first=found=done=null;top.beam(r.beam);
      for(const i of edges)i.value="";
      draw();two.focus();
    },true);
    one.body.append(k.p("Use plain white paper and a black marker of about 1 mm. Lay the paper flat so that it does not curl, and close the lid."),
      k.fields(k.field("Height of the paper above the bed, mm (0 when it lies on the bed)",high)),take);

    // 2 ------------------------------------------------------------- area
    const two=k.step(box,2,"Choose the drawing");
    const hint=k.p("","sk-lead");hint.setAttribute("role","status");
    two.body.append(hint);
    const bed=k.bed(two.body,"Photo of the bed. Click two opposite corners around the drawing, or type the edges below.","Take the photo first.");
    const edges=[490,290,490,290].map(most=>k.number(null,0,most,.1));
    const kinds=[["centerline","Pen lines. The laser follows the middle of each stroke."],["outline","Filled shapes. The laser goes around the edge."]]
      .map(([value,text],i)=>{const c=k.check(text,!i,"radio");c.input.name="trace-kind";c.input.value=value;c.input.onchange=stale;return c;});
    const dark=k.number(null,5,90),small=k.number(null,.25,50,.25),gap=k.number(null,0,10,.5);
    const more=el("details","");
    more.append(el("summary","If lines are missing or there are too many"),
      k.p("Leave these empty for the automatic setting."),
      k.fields(k.field("How dark a line must be, 5 to 90 % (lower finds paler lines)",dark),k.field("Ignore marks smaller than, mm (normally 1)",small),
        k.field("Close gaps up to, mm (normally 1)",gap)));
    const find=k.button("Find the lines",async()=>{
      found=done=null;draw();
      const r=await shop.call("trace/find",{photo:shot.photo,region:area,mode:kinds.find(c=>c.input.checked).input.value,
        ...Object.fromEntries([["threshold",dark],["smallest_mm",small],["join_mm",gap]].filter(([,i])=>i.value!=="").map(([key,i])=>[key,i.valueAsNumber]))});
      if(!r.ok)throw Error(r.reason);
      found=r;top.beam(r.beam);draw();three.focus();
    },true);
    two.body.append(k.p("Or type the edges, in mm from the top left of the bed:"),
      k.fields(...["Left","Top","Right","Bottom"].map((name,i)=>k.field(name,edges[i]))),...kinds.map(c=>c.label),more,find);

    // 3 ------------------------------------------------------------- check
    const three=k.step(box,3,"Check the lines");
    const verdict=k.p("","sk-lead"),notes=el("div",""),zoom=el("canvas",""),frame=el("div","");
    verdict.setAttribute("role","status");zoom.setAttribute("role","img");frame.className="lv-bed";frame.append(zoom);
    const yes=k.button("These lines are right",async()=>{
      const r=await shop.call("trace/confirm",{photo:shot.photo,id:found.id,digest:found.digest});
      if(!r.ok)throw Error(r.reason);
      done=r;draw();four.focus();
    },true);
    three.body.append(verdict,notes,frame,k.p("The coloured lines are what the laser will follow. If something is wrong, change step 2 and look again."),yes);

    // 4 ------------------------------------------------------------- hand over
    const four=k.step(box,4,"Use it in LightBurn");
    const hand=el("details","");
    const put=again=>shop.call("trace/lightburn",{photo:shot.photo,again});
    const send=k.button("Put it in LightBurn",async()=>{
      const r=await put(false);
      send.enable(false);twice.hidden=false;
      return "Sent to LightBurn, at the place where the paper lies. You can move it there."+
        (r.others?" LightBurn already held "+r.others+" other shape"+(r.others===1?"":"s")+". They are still there.":"");
    },true);
    const twice=k.small("Import it again",async()=>{
      if(!confirm("Delete the first copy in LightBurn before you import again. Otherwise it is cut twice. Import now?"))return;
      try{await put(true);send.say("Imported again.","sk-good");}catch(e){send.say(e.message,"sk-bad");}
    });
    const save=k.button("Save the file instead",async()=>{await k.download("trace/file",{photo:shot.photo},done.file);return "Saved as "+done.file+".";});
    four.body.append(k.p("Take the paper off the bed before you cut. Set the power and speed in LightBurn. The job starts only with the button on the Laserbox."),
      send,twice,save,hand);

    function stale(){if(found||done){found=done=null;draw();}}
    function paint(){
      bed.over(c=>{
        if(area){const [l,t,r,b]=area;k.stroke(c,[[l,t],[r,t],[r,b],[l,b]],"#116954",{closed:true,width:1.2});}
        if(first)k.ring(c,...first,3,"#116954");
      });
      k.put(hint,area?"Chosen: "+num(area[2]-area[0])+" x "+num(area[3]-area[1])+" mm. Only paper may be inside, with clear paper all around the drawing.":
        first?"Now click the opposite corner.":"Click one corner of the drawing, then the opposite corner. Leave clear paper all around it.");
    }
    function setArea(next,typed){
      area=next;first=null;
      if(!typed)edges.forEach((i,n)=>{i.value=num(area[n]);});
      stale();draw();
    }
    bed.onpoint((x,y)=>{
      if(!shot)return;
      if(!first){first=[x,y];area=null;stale();return draw();}
      const [u,v]=first,next=[Math.min(x,u),Math.min(y,v),Math.max(x,u),Math.max(y,v)];
      if(next[2]-next[0]<5||next[3]-next[1]<5)return k.put(hint,"That is too small. Click the opposite corner, at least 5 mm away.");
      setArea(next);
    });
    for(const i of edges)i.oninput=()=>{
      const v=edges.map(n=>n.valueAsNumber);
      if(edges.every(n=>n.value!==""&&n.validity.valid)&&v[2]-v[0]>=5&&v[3]-v[1]>=5)setArea(v,true);
      else{area=first=null;stale();draw();}
    };
    for(const i of [dark,small,gap])i.oninput=stale;

    /* The chosen part of the photo, enlarged. Lines are too fine to judge on the whole bed. */
    function enlarge(){
      const [l,t,r,b]=area,edge=2,x=Math.max(0,l-edge),y=Math.max(0,t-edge),w=Math.min(490,r+edge)-x,h=Math.min(290,b+edge)-y;
      const s=Math.min(1600/w,1100/h),c=zoom.getContext("2d");
      zoom.width=Math.round(w*s);zoom.height=Math.round(h*s);
      bed.over(null);c.drawImage(bed.canvas,x*4,y*4,w*4,h*4,0,0,zoom.width,zoom.height);paint();
      c.setTransform(s,0,0,s,-x*s,-y*s);
      const path=new Path2D();
      for(const line of found.overlay){line.points.forEach(([u,v],i)=>i?path.lineTo(u,v):path.moveTo(u,v));if(line.closed)path.closePath();}
      c.lineJoin=c.lineCap="round";
      c.lineWidth=5/s;c.strokeStyle="#ffffffc0";c.stroke(path);c.lineWidth=2.5/s;c.strokeStyle="#d1006c";c.stroke(path);
    }
    function draw(){
      two.lock(shot?"":"Take the photo first.");
      three.lock(found?"":shot?"Find the lines first.":"Take the photo first.");
      four.lock(done?"":"Check the lines and confirm them first.");
      if(shot)paint();
      find.enable(!!area);
      if(found){
        const n=found.overlay.length,size=found.size_mm;
        k.put(verdict,n+(n===1?" line":" lines")+" found, "+size[0]+" x "+size[1]+" mm in all. Compare this size with a ruler.");
        zoom.setAttribute("aria-label","The drawing, enlarged, with the "+n+" lines that were found");
        notes.replaceChildren(...found.warnings.map(t=>k.p(t,"sk-warn")),
          ...(found.specks_removed?[k.p(found.specks_removed+" tiny mark"+(found.specks_removed===1?" was":"s were")+" ignored.")]:[]),
          k.p("Lines thinner than "+found.limits.line_mm+" mm or closer together than "+found.limits.gap_mm+" mm can be missed."));
        enlarge();yes.enable(!done);if(!done)yes.say("");
      }
      if(done){hand.replaceChildren(el("summary","Place it by hand"),k.list(done.steps));if(send.box!==done){send.box=done;send.enable(true);send.say("");save.say("");twice.hidden=true;}}
    }
    draw();
    shop.call("trace/status").then(s=>{if(!shot)top.beam(s.beam);}).catch(e=>take.say(e.message,"sk-bad"));
  }});
