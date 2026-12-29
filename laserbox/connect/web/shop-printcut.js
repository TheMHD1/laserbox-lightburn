"use strict";
/* Print a design with four marks, then cut exactly around it. Routes in laserbox/shop/web_printcut.py. */
shop.register({id:"printcut",title:"Print and cut",
  build(box){
    const k=shopKit,num=k.num;
    let sheets=[],shown=null,confirmed=null;
    const top=k.open(box,"Print and cut",
      "Print a design on your normal printer with four round marks. The camera finds the marks and the laser cuts along your cut line.");

    // 1
    const one=k.step(box,1,"Make the sheet to print");
    const design=k.design(one.body,svg=>shop.call("printcut/look",{svg}),()=>{make.enable(design.ready);});
    const paper=k.select([["letter","Letter"],["a4","A4"],["legal","Legal"],["a3","A3"],["tabloid","Tabloid"],["","As large as the design"]]);
    const tips=el("div","");
    const make=k.button("Make the sheet",async()=>{
      const r=await shop.call("printcut/sheet",{svg:design.svg,name:design.name,colours:design.colours,paper:paper.value||null});
      tips.replaceChildren(...r.warnings.map(w=>k.p(w.text,"sk-warn")),k.list(r.instructions));
      sheets=[r.sheet,...sheets];choose(r.sheet.id);two.focus();
      return "Sheet made and stored.";
    },true);
    make.enable(false);
    one.body.append(k.p("Already printed a sheet? Go straight to step 2."),k.fields(k.field("Paper",paper)),make);

    // 2
    const two=k.step(box,2,"Print it");
    const pick=k.select([]),about=k.p("");
    const get=k.button("Save the file to print",async()=>{
      const s=sheet();await k.download("printcut/print",{sheet:s.id},"Print - "+s.name+".svg");
      return "Saved. Open it in your drawing or print program and print at 100 %.";
    },true);
    pick.onchange=()=>{shown=confirmed=null;draw();};
    two.body.append(k.fields(k.field("Sheet",pick)),about,get,tips);

    // 3
    const three=k.step(box,3,"Lay it on the bed and take the photo");
    const thick=k.number(.3,0,20,.1);
    const take=k.button("Take the photo and find the marks",async()=>{
      const r=await shop.call("printcut/find",{sheet:pick.value,thickness:thick.valueAsNumber},60000);
      await bed.photo("printcut/picture",{photo:r.photo});
      shown=r;confirmed=null;top.beam(r.beam);okay.say("");draw();four.focus();
    },true);
    three.body.append(k.p("Printed side up, flat, corners held down, all four marks visible. Close the lid. Do not touch the sheet after the photo."),
      k.fields(k.field("Height of the printed surface above the bed, mm",thick)),
      k.p("For paper alone this is about 0.1 to 0.3 mm. For a print on a board, add the thickness of the board."),take);

    // 4
    const four=k.step(box,4,"Check the cut line and confirm");
    const verdict=k.p("","sk-lead"),bed=k.bed(four.body,"Photo of the bed with the found marks and the cut line","No photo yet."),notes=el("div","");
    verdict.setAttribute("role","status");four.body.prepend(verdict);
    const okay=k.button("Yes, cut here",async()=>{
      confirmed=await shop.call("printcut/confirm",{photo:shown.photo,preview:shown.preview});
      after.show(confirmed);draw();five.focus();
    },true);
    const again=k.small("Take another photo",()=>{three.focus();take.button.focus();});
    const row=el("div","");row.className="controls";row.append(again);
    four.body.append(notes,okay,row);

    // 5
    const five=k.step(box,5,"Send it to LightBurn");
    const after=k.lightburn(five.body,"printcut",()=>shown.photo);

    const sheet=()=>sheets.find(s=>s.id===pick.value);
    function choose(id){
      pick.replaceChildren(...sheets.map(s=>{const o=el("option",s.name+", "+new Date(s.created*1000).toLocaleString([],{dateStyle:"medium",timeStyle:"short"}));o.value=s.id;return o;}));
      if(id)pick.value=id;
      shown=confirmed=null;draw();
    }
    function draw(){
      const s=sheet();
      two.lock(s?"":"Make a sheet first.");three.lock(s?"":"Make and print a sheet first.");
      four.lock(shown?"":"Take the photo first.");five.lock(confirmed?"":"Confirm the cut line first.");
      if(s)k.put(about,"Page "+num(s.page_mm[0])+" x "+num(s.page_mm[1])+" mm. "+(s.cut_colours.length?"Cut line: "+s.cut_colours.join(", ")+". It is not printed.":"Every printed line is also cut."));
      if(!shown)return;
      const o=shown.overlay;
      bed.over(c=>{
        for(const m of o.marks)k.ring(c,...m.photo,8,m.id?"#0b8a5f":"#6d7b77",m.id?[]:[2.5,2]);
        for(const m of o.missing)k.ring(c,...m.photo,8,"#c0271b",[2.5,2]);
        for(const l of o.lines)k.stroke(c,l.points,"#d1006c");
      });
      verdict.className="sk-lead "+(shown.ok?"":"sk-bad");
      k.put(verdict,!shown.ok?shown.reason:"Found "+shown.marks+" of 4 marks. The pink line is where the laser cuts."+
        (shown.expected_error_mm!==null?" Expect it within about "+num(shown.expected_error_mm)+" mm.":""));
      notes.replaceChildren(...shown.warnings.map(t=>k.p(t,"sk-warn")),...(o.missing.length?[k.p("The red dashed ring is a mark that was not seen.")]:[]));
      okay.hidden=!shown.ok;okay.enable(shown.ok&&!confirmed);
      if(confirmed)okay.say("Confirmed.","sk-good");
    }
    draw();
    shop.call("printcut/status").then(s=>{
      sheets=[...sheets,...s.sheets.filter(t=>!sheets.some(u=>u.id===t.id))];
      if(!shown){top.beam(s.beam);choose(pick.value);}
      if(!s.ready){design.svg=null;make.enable(false);make.say("This needs the installed program, because it saves files.","sk-bad");}
    }).catch(e=>make.say(e.message,"sk-bad"));
  }});
