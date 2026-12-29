"use strict";
/* The offcut shelf: keep left-over pieces, find one with room for a design. Routes in laserbox/shop/web_offcuts.py. */
shop.register({id:"offcuts",title:"Offcut shelf",
  build(box){
    const k=shopKit,num=k.num,call=async(name,data,ms)=>{
      const r=await shop.call("offcuts/"+name,data,ms);
      if(r.ok===false)throw Error(r.reason);
      return r;
    };
    const top=k.open(box,"Offcut shelf","Photograph a left-over piece once. Later, find a piece with enough room for your next design.");
    const tabs=el("div",""),views={},buttons={};
    tabs.className="switches";tabs.style.marginTop="14px";tabs.setAttribute("role","group");tabs.setAttribute("aria-label","Offcut shelf");box.append(tabs);
    for(const [id,text] of [["list","My pieces"],["add","Add a piece"],["fit","Find room for a design"]]){
      const v=el("div",""),b=k.small(text,()=>go(id));
      v.id="offcuts-"+id;views[id]=v;buttons[id]=b;tabs.append(b);box.append(v);
    }
    let materials=[];
    function go(id){
      for(const n in views){views[n].hidden=n!==id;buttons[n].setAttribute("aria-pressed",String(n===id));}
      if(id!=="add")refresh();
    }
    const area=mm2=>num(mm2/100,0)+" cm²";
    const about=p=>p.material+", "+num(p.thickness,2)+" mm · "+p.size_mm[0]+" x "+p.size_mm[1]+" mm · "+area(p.area_mm2)+" usable";

    /* One piece drawn to scale, with what is missing from it and, optionally, a design on it. */
    function drawing(piece,lines=[],extra=[]){
      const c=el("canvas",""),g=c.getContext("2d"),[w,h]=piece.size_mm,s=Math.min(440/w,280/h);
      c.width=Math.ceil(w*s)+16;c.height=Math.ceil(h*s)+16;c.style.width=c.width/2+"px";c.style.maxWidth="100%";
      c.setAttribute("role","img");c.setAttribute("aria-label","Shape of piece "+piece.id+(lines.length?" with the design on it":""));
      g.setTransform(s,0,0,s,8,8);g.lineWidth=2/s;g.lineJoin="round";
      const shape=(points,closed=true)=>{g.beginPath();points.forEach(([x,y],i)=>i?g.lineTo(x,y):g.moveTo(x,y));if(closed)g.closePath();};
      shape(piece.outline);g.fillStyle="#e9d9b8";g.fill();g.strokeStyle="#173a36";g.stroke();
      for(const points of [...piece.holes.map(q=>q.points),...extra]){shape(points);g.fillStyle="#10272a";g.fill();}
      g.strokeStyle="#d1006c";for(const line of lines){shape(line.points,line.closed);g.stroke();}
      return c;
    }

    // ============================================================= my pieces
    const which=k.select([["shelf","On the shelf"],["used","Used up"],["deleted","Removed"]]),rows=el("ul",""),empty=k.p("","sk-lead"),told=k.p("");
    rows.className="sk-rows";told.setAttribute("role","status");which.onchange=()=>refresh();
    views.list.append(k.fields(k.field("Show",which)),told,empty,rows);
    const say=(text,bad)=>{told.className=bad?"sk-bad":"sk-good";k.put(told,text);};
    async function change(p,changes,text){
      try{await call("update",{piece:p.id,...changes});say(text);}catch(e){say(e.message,true);}
      refresh(true);
    }
    function row(p){
      const li=el("li",""),text=el("span",""),name=el("strong","Piece "+p.id),act=(t,work)=>k.small(t,work,t+", piece "+p.id);
      text.append(name,k.p(about(p)),k.p(p.note));
      if(p.touches.length)text.append(k.p("The photo did not show the whole piece. It may be larger."));
      li.append(drawing(p),text);
      const c=el("div","");c.className="controls";
      if(p.status==="shelf")c.append(act("Change the note",()=>{
        const note=prompt("Note for piece "+p.id,p.note);
        if(note!==null)change(p,{note},"The note was saved.");
      }),act("Mark as used up",()=>change(p,{status:"used"},"Piece "+p.id+" is used up.")),act("Remove",()=>change(p,{status:"deleted"},"Piece "+p.id+" was removed. You can still find it under Removed.")));
      else c.append(act("Put back on the shelf",()=>change(p,{status:"shelf"},"Piece "+p.id+" is back on the shelf.")));
      if(p.status==="deleted")c.append(act("Erase for good",async()=>{
        if(!confirm("Erase piece "+p.id+" for good? This cannot be undone."))return;
        try{await call("erase",{piece:p.id,confirm:true});say("Piece "+p.id+" was erased.");}catch(e){say(e.message,true);}
        refresh(true);
      }));
      li.append(c);return li;
    }
    async function refresh(keep=false){
      if(!keep)k.put(told,"");
      try{
        const s=await call("shelf",{show:which.value});
        top.beam(s.beam);materials=s.materials;
        for(const [value,text] of [["shelf","On the shelf"],["used","Used up"],["deleted","Removed"]])
          [...which.options].find(o=>o.value===value).textContent=text+(s.ready?" ("+s.counts[value]+")":"");
        rows.replaceChildren(...s.pieces.map(row));
        k.put(empty,!s.ready?"This needs the installed program, because it saves files.":s.pieces.length?"":
          which.value==="shelf"?"The shelf is empty. Lay a left-over piece on the bed and choose Add a piece.":"Nothing here.");
        for(const b of [buttons.add,buttons.fit])b.disabled=!s.ready;
        choices();
      }catch(e){rows.replaceChildren();k.put(empty,"");say(e.message,true);}
    }

    // ================================================ what to cut, used twice
    function chooser(host,name,changed){
      const wide=k.number(null,1,490,.1),high=k.number(null,1,290,.1),file=el("div",""),size=k.fields(k.field("Width, mm",wide),k.field("Height, mm",high));
      const kinds=[["size","A size I type"],["file","A design file (SVG)"],["toolpath","The drawing on the Toolpath page"]].map(([value,text],i)=>{
        const c=k.check(text,!i,"radio");c.input.name=name;c.input.value=value;c.input.onchange=pick;return c;});
      const art=k.design(file,svg=>shop.call("offcuts/look",{svg}),changed);
      const kind=()=>kinds.find(c=>c.input.checked).input.value;
      function pick(){size.hidden=kind()!=="size";file.hidden=kind()!=="file";changed();}
      wide.oninput=high.oninput=changed;
      host.append(...kinds.map(c=>c.label),size,file);size.hidden=false;file.hidden=true;
      return ()=>{
        if(kind()==="size")return {source:"size",width:wide.valueAsNumber,height:high.valueAsNumber};
        if(kind()==="toolpath")return {source:"toolpath"};
        if(!art.ready)throw Error("Choose a design file and its lines first.");
        return {source:"file",svg:art.svg,colours:art.colours};
      };
    }
    const placeText=(at,from)=>"Centre at "+num(at.center[0])+" mm from the left and "+num(at.center[1])+" mm from the top of "+from+
      (at.rotation_deg?", turned "+at.rotation_deg+"° clockwise":", not turned")+". The nearest edge is "+num(at.clearance_mm)+" mm away.";

    // ============================================================= add a piece
    let shot=null,shapes=[[]],hand=false,seen=null,kept=null,saved=null,lines=null;
    const one=k.step(views.add,1,"Lay the piece on the bed");
    const thick=k.number(3,.1,20,.1);
    const take=k.button("Take the photo",async()=>{
      shot=seen=kept=saved=lines=null;draw();                          // nothing can be clicked on the old photo
      const r=await call("photo",{thickness:thick.valueAsNumber});
      await bed.photo("offcuts/picture",{photo:r.photo});
      shot=r;shapes=[[]];hand=false;seen=kept=saved=lines=null;top.beam(r.beam);draw();two.focus();
    },true);
    one.body.append(k.p("Lay one piece flat, away from the walls of the bed. Take out loose parts and close the lid."),k.fields(k.field("Thickness, mm (measure it)",thick)),take);

    const two=k.step(views.add,2,"Outline the piece");
    const hint=k.p("","sk-lead");hint.setAttribute("role","status");two.body.append(hint);
    const bed=k.bed(two.body,"Photo of the bed with the outline of the piece","Take the photo first.");
    const auto=k.button("Find the edges for me",async()=>{
      hand=false;shapes=[[]];seen=kept=saved=lines=null;draw();
      try{seen=await call("find",{photo:shot.photo});}catch(e){hand=true;draw();throw e;}
      accept();
    },true);
    const byHand=k.small("Mark the corners myself",()=>{hand=true;shapes=[[]];seen=kept=saved=lines=null;auto.say("");draw();});
    const px=k.number(null,0,490,.1),py=k.number(null,0,290,.1),marking=el("div","");
    const add=k.small("Add this corner",()=>{
      if(![px,py].every(i=>i.value!==""&&!i.validity.rangeUnderflow&&!i.validity.rangeOverflow))return k.put(hint,"Type both numbers, X from 0 to 490 and Y from 0 to 290.");
      corner(px.valueAsNumber,py.valueAsNumber);px.value=py.value="";px.focus();
    });
    const undo=k.small("Undo",()=>{if(!shapes.at(-1).length&&shapes.length>1)shapes.pop();shapes.at(-1).pop();changed();});
    const hole=k.small("Mark a hole",()=>{shapes.push([]);draw();});
    const use=k.button("Use this outline",async()=>{
      const [outline,...holes]=shapes.filter((s,i)=>!i||s.length);
      seen=await call("manual",{photo:shot.photo,outline,holes});accept();
    },true);
    const row2=el("div","");row2.className="controls";row2.append(add,undo,hole);
    marking.append(k.p("Click the corners on the photo in order, or type them in mm from the top left of the bed."),k.fields(k.field("X",px),k.field("Y",py)),row2,use);
    const line2=el("div","");line2.className="controls";line2.append(byHand);
    two.body.append(auto,line2,marking);
    function corner(x,y){if(!hand)return;if(shapes.at(-1).length>=48)return k.put(hint,"Use up to 48 corners.");shapes.at(-1).push([num(x,2),num(y,2)]);changed();}
    function changed(){seen=kept=saved=lines=null;draw();}
    bed.onpoint(corner);

    const three=k.step(views.add,3,"Check the outline");
    const pick=el("div",""),facts=el("div","");facts.setAttribute("role","status");
    let piece=0,allow=new Set();
    const yes=k.button("This outline is right",async()=>{
      kept=await call("confirm",{id:seen.id,digest:seen.digest,piece,allow:[...allow]});
      saved=lines=null;draw();four.focus();
    },true);
    three.body.append(pick,facts,yes);
    function accept(){piece=0;allow=new Set();top.beam(seen.beam);draw();three.focus();}

    const four=k.step(views.add,4,"Put it on the shelf");
    const kind=el("input",""),note=el("input",""),known=el("datalist","");
    kind.maxLength=60;note.maxLength=300;known.id="offcuts-known";kind.setAttribute("list",known.id);
    const keep=k.button("Save this piece",async()=>{
      saved=(await call("save",{id:seen.id,material:kind.value,note:note.value})).piece;draw();
      refresh(true);
      return "Saved as piece "+saved.id+". Write "+saved.id+" on the material, so you can find it again.";
    },true);
    four.body.append(k.fields(k.field("Material, for example White acrylic",kind),k.field("Note, for example where it is kept (optional)",note)),known,keep);

    const five=k.step(views.add,5,"Use it now (optional)");
    const nowArt=chooser(five.body,"offcuts-now",()=>{if(lines){lines=null;paint();}}),nowGap=k.number(5,0,100,.5),nowTurn=k.check("The design may be turned",true),answer=k.p("","sk-lead");
    const now=k.button("Find a place on this piece",async()=>{
      lines=null;k.put(answer,"");
      const r=await call("fit_on_bed",{...nowArt(),photo:shot.photo,id:seen.id,margin:nowGap.valueAsNumber,turn:nowTurn.input.checked});
      lines=r.lines;top.beam(r.beam);paint();
      k.put(answer,placeText(r.placement,"the bed")+" "+r.warnings.join(" ")+" The photo in step 2 shows it. Put the design there in LightBurn.");
    },true);
    five.body.append(k.fields(k.field("Free edge around it, mm",nowGap)),nowTurn.label,now,answer);

    const MARK={mark:"Dark mark",faint:"Pale lines"};
    function paint(){
      bed.over(c=>{
        if(seen)seen.pieces.forEach((p,i)=>{
          k.stroke(c,p.outline,i===piece?"#116954":"#7b8a85",{closed:true,width:1.3});
          if(i===piece)p.holes.forEach((h,n)=>{
            k.stroke(c,h.points,allow.has(n)?"#7b8a85":"#c0271b",{closed:true,width:.9,dash:allow.has(n)?[2,2]:[]});
            if(h.kind!=="opening")k.tag(c,String(n+1),...h.points[0],"#8f1d14");
          });
          if(seen.pieces.length>1){const xs=p.outline.map(q=>q[0]),ys=p.outline.map(q=>q[1]);k.tag(c,"Sheet "+(i+1),(Math.min(...xs)+Math.max(...xs))/2,(Math.min(...ys)+Math.max(...ys))/2);}
        });
        else shapes.forEach((s,i)=>{
          if(s.length>1)k.stroke(c,s,i?"#c0271b":"#116954",{closed:s.length>2,width:1.2});
          for(const [x,y] of s)k.ring(c,x,y,2,i?"#c0271b":"#116954");
        });
        for(const l of lines||[])k.stroke(c,l.points,"#d1006c",{closed:l.closed,width:.9});
      });
    }
    function draw(){
      two.lock(shot?"":"Take the photo first.");
      three.lock(seen?"":shot?"Outline the piece first.":"Take the photo first.");
      four.lock(kept?"":"Check the outline and confirm it first.");
      five.lock(kept?"":"Check the outline and confirm it first.");
      marking.hidden=!hand;byHand.hidden=hand;
      const n=shapes.at(-1).length;
      use.enable(shapes[0].length>2&&(shapes.length===1||n===0||n>2));undo.disabled=!shapes[0].length;hole.disabled=shapes.length===1?n<3:n<3;
      if(shot){
        paint();
        k.put(hint,seen?"Green is the edge of the piece. Red areas are left out.":!hand?"Let the program find the edges. Clear, black and very dark pieces must be marked by hand.":
          shapes.length>1?"Hole "+(shapes.length-1)+": "+n+" corners. The shape closes by itself.":"Outline: "+n+" corners. The shape closes by itself.");
      }
      if(seen){
        const p=seen.pieces[piece];
        pick.replaceChildren();
        if(seen.pieces.length>1){
          pick.append(k.p("More than one sheet was found. Which one do you want to keep?"));
          seen.pieces.forEach((q,i)=>{const c=k.check("Sheet "+(i+1)+", "+q.size_mm[0]+" x "+q.size_mm[1]+" mm",i===piece,"radio");
            c.input.name="offcuts-sheet";c.input.onchange=()=>{piece=i;allow=new Set();kept=saved=lines=null;draw();pick.querySelectorAll("input")[i].focus();};pick.append(c.label);});
        }
        const asks=p.holes.map((h,i)=>[h,i]).filter(([h])=>h.kind!=="opening").map(([h,i])=>{
          const c=k.check(MARK[h.kind]+" "+(i+1)+" is solid material and may be used",allow.has(i));
          c.input.onchange=()=>{c.input.checked?allow.add(i):allow.delete(i);kept=saved=lines=null;draw();facts.querySelector('[data-hole="'+i+'"]').focus();};
          c.input.dataset.hole=i;return c.label;});
        facts.replaceChildren(k.p(p.size_mm[0]+" x "+p.size_mm[1]+" mm. Compare this with a ruler.","sk-lead"),
          ...[...seen.warnings,...p.warnings].map(t=>k.p(t,"sk-warn")),
          ...(p.edge_error_mm?[k.p("The edge may be off by "+num(p.edge_error_mm)+" mm. Leave at least that much free.")]:[]),...asks);
        yes.enable(!kept);if(!kept)yes.say("");
      }
      keep.enable(!saved);if(!saved)keep.say("");if(!lines)k.put(answer,"");if(!kept)now.say("");
    }

    // ============================================================= find room
    const a=k.step(views.fit,1,"What do you want to cut?"),art=chooser(a.body,"offcuts-art",()=>clear());
    const b=k.step(views.fit,2,"Which pieces may be used?");
    const mat=el("select",""),mm=k.number(null,.1,21,.1),free=k.number(5,0,100,.5),turn=k.check("The design may be turned",true);
    mat.onchange=mm.oninput=free.oninput=turn.input.onchange=()=>clear();
    let result=null;
    const search=k.button("Look on the shelf",async()=>{
      clear();
      const r=await call("fit",{...art(),margin:free.valueAsNumber,material:mat.value||null,thickness:mm.value===""?null:mm.valueAsNumber,turn:turn.input.checked},30000);
      result=r;show();c3.focus();
    },true);
    b.body.append(k.fields(k.field("Material",mat),k.field("Thickness, mm (empty for any)",mm),k.field("Free edge around the design, mm",free)),turn.label,search);
    const c3=k.step(views.fit,3,"Take the piece"),head=k.p("","sk-lead"),hits=el("ul","");
    head.setAttribute("role","status");hits.className="sk-rows";c3.body.append(head,hits);
    function choices(){
      const old=mat.value,any=el("option","Any material");any.value="";
      mat.replaceChildren(any,...materials.map(m=>{const o=el("option",m);o.value=m;return o;}));
      if(materials.includes(old))mat.value=old;
      known.replaceChildren(...materials.map(m=>{const o=el("option","");o.value=m;return o;}));
    }
    function clear(){if(result)search.say("");result=null;show();}
    function show(){
      c3.lock(result?"":"Look on the shelf first.");
      if(!result)return;
      const n=result.matches.length;
      k.put(head,n?n+(n===1?" piece has":" pieces have")+" room. The smallest is first.":
        !result.considered?"There is no such piece on the shelf.":result.complete?"No room was found on "+result.considered+" piece"+(result.considered===1?"":"s")+". A very tight fit can be missed. Try a smaller free edge.":
        "The search ran out of time before every piece was checked. Choose a material and thickness, then look again.");
      hits.replaceChildren(...result.matches.map((m,i)=>{
        const li=el("li",""),text=el("span",""),out=el("div","");
        text.append(el("strong","Piece "+m.piece.id),k.p(about(m.piece)),k.p(m.piece.note),k.p(placeText(m.placement,"the piece")),...m.warnings.map(t=>k.p(t,"sk-warn")));
        const cut=k.button("I have cut it. Take this area off",async()=>{
          const u=await call("use",{search:result.search,match:i});
          const ok=k.button("Yes, save the smaller piece",async()=>{
            const p=(await call("used",{id:u.id,digest:u.digest})).piece;
            out.replaceChildren(k.p("Saved. Piece "+p.id+" now has "+area(p.area_mm2)+" usable.","sk-good"));cut.enable(false);
          },true);
          out.replaceChildren(drawing(m.piece,[],u.used),k.p("The dark area will be marked as used. Usable before "+area(u.area_before_mm2)+", after "+area(u.area_after_mm2)+"."),ok);
        });
        li.append(drawing(m.piece,m.lines),text,cut,out);return li;
      }));
    }
    c3.body.append(k.p("Lay the piece on the bed and use Add a piece, step 5, to get the exact place on the bed before you cut."));

    this.show=now=>{if(now&&!views.list.hidden)refresh(true);};
    draw();show();go("list");
  }});
