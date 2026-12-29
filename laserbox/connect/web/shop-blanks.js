"use strict";
/* One design on every loose blank. Routes in laserbox/shop/web_blanks.py. */
shop.register({id:"blanks",title:"Loose blanks",
  build(box){
    const k=shopKit,num=k.num;
    let found=null,art=null,shown=null,turns={},use={},confirmed=null,serial=0,timer=null;
    const top=k.open(box,"Put a design on loose blanks",
      "Lay several blanks on the bed in any direction. The camera finds them and the design is placed on each one.");

    // 1
    const one=k.step(box,1,"Choose the design");
    const design=k.design(one.body,async svg=>{const r=await shop.call("blanks/design",{svg});art=r.design;return r;},()=>{draw();later();});

    // 2
    const two=k.step(box,2,"Lay out the blanks and take the photo");
    const thick=k.number(3,0,20,.1),shape=k.select([["","Any size"],["rect","Rectangle"],["round","Round"]]),
      wide=k.number(60,8,490,.1),high=k.number(30,8,490,.1);
    const wideBox=k.field("Width, mm",wide),highBox=k.field("Height, mm",high);
    const sizes=()=>{wideBox.hidden=!shape.value;highBox.hidden=shape.value!=="rect";
      wideBox.firstChild.textContent=shape.value==="round"?"Diameter, mm":"Width, mm";};
    shape.onchange=sizes;sizes();
    const take=k.button("Take the photo and find the blanks",async()=>{
      const wanted=shape.value?{shape:shape.value,width:wide.valueAsNumber,...(shape.value==="rect"?{height:high.valueAsNumber}:{}) }:null;
      const r=await shop.call("blanks/find",{thickness:thick.valueAsNumber,wanted},60000);
      await bed.photo("blanks/picture",{photo:r.photo});
      accept(r);three.focus();
      const n=r.blanks.length;return n?n+(n===1?" piece found.":" pieces found."):"No pieces found.";
    },true);
    two.body.append(k.p("Leave at least 5 mm between the blanks. Close the lid. Do not touch anything after the photo."),
      k.fields(k.field("Blank thickness, mm",thick),k.field("Size of the blanks",shape),wideBox,highBox),take);

    // 3
    const three=k.step(box,3,"Check every blank");
    const why=k.p(""),bed=k.bed(three.body,"Photo of the bed with the blanks and the design. The list below says the same in words.","No photo yet."),
      rows=el("ul",""),notes=el("div",""),margin=k.number(2,0,100,.5);
    why.setAttribute("role","status");rows.className="sk-rows";
    three.body.prepend(why);
    const hand=el("details",""),x=k.number(null,0,490,.1),y=k.number(null,0,290,.1),w=k.number(60,3,490,.1),h=k.number(30,3,490,.1),
      angle=k.number(0,-360,360,.5),round=k.check("Round, width is the diameter",false);
    const add=k.button("Add this blank",async()=>{
      await change([{op:"add",space:"bed",shape:round.input.checked?"round":"rect",x:x.valueAsNumber,y:y.valueAsNumber,
        width:w.valueAsNumber,...(round.input.checked?{}:{height:h.valueAsNumber,rotation_deg:angle.valueAsNumber||0})}]);
      return "Added.";
    });
    hand.append(el("summary","Add a clear or dark blank by hand"),
      k.p("Click the middle of the blank on the photo, or type its position from the top left of the bed. Then give its size."),
      k.fields(k.field("Middle X, mm",x),k.field("Middle Y, mm",y),k.field("Width, mm",w),k.field("Height, mm",h),k.field("Turn, degrees",angle)),round.label,add);
    bed.onpoint((u,v)=>{if(found&&hand.open){x.value=num(u);y.value=num(v);draw();}});
    x.oninput=y.oninput=()=>draw();
    margin.oninput=()=>later();
    three.body.append(rows,k.fields(k.field("Free margin around the design, mm",margin)),hand,notes);

    // 4
    const four=k.step(box,4,"Confirm the placement");
    const verdict=k.p("","sk-lead");verdict.setAttribute("role","status");
    const okay=k.button("Yes, this is right",async()=>{
      confirmed=await shop.call("blanks/confirm",{photo:found.photo,list:found.list,preview:shown.preview});
      hold=found.photo;after.show(confirmed);draw();five.focus();
    },true);
    four.body.append(verdict,k.p("Look at every blank in the photo above. The camera cannot tell which end is the top."),okay);

    // 5
    const five=k.step(box,5,"Send it to LightBurn");
    let hold=null;
    const after=k.lightburn(five.body,"blanks",()=>hold);

    function accept(r){
      // The server may give a removed number to a new piece, so only choices for pieces still in use are kept.
      const old=new Set((r.photo?[]:found.blanks).filter(b=>b.usable).map(b=>b.id));
      found={...found,...r};
      use=Object.fromEntries(r.blanks.map(b=>[b.id,b.usable&&old.has(b.id)&&b.id in use?use[b.id]:b.selected]));
      turns=Object.fromEntries(r.blanks.filter(b=>old.has(b.id)&&turns[b.id]).map(b=>[b.id,turns[b.id]]));
      top.beam(r.beam);shown=confirmed=null;draw();later(0);
    }
    async function change(edits){
      accept(await shop.call("blanks/correct",{photo:found.photo,list:found.list,edits}));
    }
    const chosen=()=>found?found.blanks.filter(b=>b.usable&&use[b.id]).map(b=>b.id):[];
    function later(wait=250){
      ++serial;shown=confirmed=null;draw();clearTimeout(timer);
      if(found&&design.ready&&chosen().length)timer=setTimeout(preview,wait);
    }
    async function preview(){
      const mine=serial;
      try{
        const r=await shop.call("blanks/preview",{photo:found.photo,list:found.list,design:art,ids:chosen(),turns,
          margin:margin.valueAsNumber,colours:design.colours},60000);
        if(mine!==serial)return;
        shown=r;top.beam(r.beam);
      }catch(e){if(mine!==serial)return;shown={ok:false,reason:e.message,lines:[],placements:[],warnings:[]};}
      okay.say("");draw();
    }
    function draw(){
      three.lock(found?"":"Take the photo first.");
      four.lock(!found?"Take the photo first.":!design.ready?"Choose the design in step 1.":!chosen().length?"Tick at least one blank in step 3.":"");
      five.lock(confirmed?"":"Confirm the placement first.");
      if(!found)return;
      why.className=found.ok?"":"sk-warn";
      k.put(why,found.ok?"Untick a blank to leave it empty. Each number is shown on the photo.":found.reason);
      const place=Object.fromEntries((shown?.placements||[]).map(q=>[q.id,q]));
      const focused=document.activeElement?.dataset?.key;
      rows.replaceChildren(...found.blanks.map(b=>{
        const li=el("li",""),q=place[b.id];
        const size=b.shape==="round"?num(b.width)+" mm round":num(b.width)+" x "+num(b.height)+" mm";
        const problem=!b.usable?b.reasons.join(" "):q&&!q.fits?q.reason:b.matches===false?"Not the size you asked for.":"";
        if(b.usable){
          const c=k.check("Blank "+b.id,!!use[b.id]);c.label.style.marginTop=0;c.input.dataset.key="use"+b.id;
          c.input.onchange=()=>{use[b.id]=c.input.checked;later();};li.append(c.label);
        }else li.append(el("strong","Piece "+b.id));
        const text=el("span",size+(problem?". "+problem:""));if(problem)text.className="sk-bad";li.append(text);
        const act=(name,work,label,key)=>{const n=k.small(name,async()=>{n.disabled=true;try{await work();}catch(e){announce(e.message);n.disabled=false;}},label);
          n.dataset.key=key+b.id;li.append(n);};
        if(b.usable&&use[b.id])act("Turn 90°",async()=>{turns[b.id]=((turns[b.id]||0)+90)%360;later(0);},"Turn the design on blank "+b.id+" by 90 degrees","turn");
        if(b.can_accept)act("Use it anyway",()=>change([{op:"accept",id:b.id}]),"Use piece "+b.id+" as outlined","accept");
        act("Remove",()=>change([{op:"remove",id:b.id}]),"Remove "+b.id+" from the list","remove");
        return li;
      }));
      if(focused)rows.querySelector('[data-key="'+focused+'"]')?.focus();
      bed.over(c=>{
        for(const b of found.blanks)k.stroke(c,b.outline,!b.usable?"#c0271b":use[b.id]?"#0b8a5f":"#6d7b77",{closed:true,dash:b.usable&&use[b.id]?[]:[3,2]});
        for(const l of shown?.lines||[])k.stroke(c,l.points,"#d1006c",{width:.5});
        for(const b of found.blanks){const xs=b.outline.map(v=>v[0]),ys=b.outline.map(v=>v[1]);
          k.tag(c,String(b.id),Math.max(5,Math.min(...xs)-6),(Math.min(...ys)+Math.max(...ys))/2,b.usable?"#173a36":"#8f1d14");}
        if(hand.open&&x.value&&y.value)k.ring(c,x.valueAsNumber,y.valueAsNumber,4,"#d1006c");
      });
      notes.replaceChildren(...[...new Set([...found.warnings,...(shown?.warnings||[])])].map(t=>k.p(t)));
      const n=chosen().length;
      verdict.className="sk-lead"+(shown?.ok===false?" sk-bad":"");
      k.put(verdict,!shown?"Placing the design.":shown.ok?"The design is placed on "+n+(n===1?" blank.":" blanks."):shown.reason);
      okay.enable(!!shown?.ok&&!confirmed);
      if(confirmed)okay.say("Confirmed.","sk-good");
    }
    draw();
    shop.call("blanks/status").then(s=>{if(!found)top.beam(s.beam);}).catch(e=>take.say(e.message,"sk-bad"));
  }});
