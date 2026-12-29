"use strict";
/* Shared parts of the Shop pages that work with a bed photo. The name sorts first, so it loads first.

   const step=shopKit.step(box, 1, "Choose a sheet");     // numbered section, step.lock("why") greys it out
   shopKit.button("Take the photo", async say=>{…}, true) // one click at a time, errors shown beside it
   const bed=shopKit.bed(step.body, "Photo of the bed");  // bed.photo("align/picture",{photo}) + bed.over(c=>…) */
const shopKit=(()=>{
  try{
    const sheet=new CSSStyleSheet();
    sheet.replaceSync(`
      .sk{font-size:15px;max-width:980px}
      .sk p,.sk li{color:var(--soft);margin-top:8px}
      .sk h3{font-size:18px}
      .sk .sk-lead{font-size:16px;color:var(--ink)}
      .sk input:not([type=checkbox]):not([type=radio]),.sk select{border:1px solid #cfd9d2;border-radius:7px;padding:10px;font:inherit;background:#fff;color:var(--ink);max-width:100%;min-height:44px;display:block;margin-top:5px}
      .sk input[type=number]{width:120px}
      .sk input[type=checkbox],.sk input[type=radio]{width:20px;height:20px;margin:0 8px 0 0;vertical-align:middle}
      .sk :focus-visible{outline:3px solid #66b59e;outline-offset:2px}
      .sk h3:focus-visible{outline:none}
      .sk-fields{display:flex;flex-wrap:wrap;gap:14px 18px;align-items:flex-end;margin-top:12px}
      .sk-fields label{font-size:14px;color:var(--soft)}
      .sk .sk-choice{display:flex;align-items:center;margin-top:10px;color:var(--ink);min-height:32px}
      .sk-swatch{width:26px;height:18px;border-radius:4px;border:1px solid #0003;margin-right:8px;flex:none}
      .sk-why{font-weight:600}
      .sk .sk-bad{color:#8f1d14;font-weight:600}
      .sk .sk-good{color:#0b6e4e;font-weight:600}
      .sk .sk-warn{border-radius:9px;padding:11px 13px;color:#70461c;background:#fff4df;font-weight:500}
      .sk .sk-empty{position:absolute;inset:0;margin:0;display:grid;place-items:center;text-align:center;color:#dce7e2;padding:16px;pointer-events:none}
      .sk ul,.sk ol{padding-left:22px;margin:0}
      .sk .sk-rows{list-style:none;padding:0}
      .sk .sk-rows li{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;padding:9px 0;margin:0;border-bottom:1px solid var(--line);color:var(--ink)}
      .sk .sk-rows span{flex:1;min-width:200px}
      .sk summary{cursor:pointer;font-weight:600;color:var(--ink);padding:8px 0}`);
    document.adoptedStyleSheets=[...document.adoptedStyleSheets,sheet];
  }catch{/* Old browsers show the pages without these details. */}

  const num=(n,digits=1)=>Number(n.toFixed(digits));
  function p(text,name=""){const n=el("p",text);n.className=name;n.hidden=!text;return n;}
  function put(node,text){node.textContent=text||"";node.hidden=!text;}
  function open(box,title,lead){
    box.classList.add("sk");
    const beam=p("","sk-warn");
    box.append(el("h2",title),p(lead,"sk-lead"),beam);
    /* note is beam_note() from the server. */
    return {beam(note){beam.className=note.warning?"sk-warn":"sk-good";put(beam,note.warning||note.text);}};
  }
  function step(box,n,title){
    const section=el("section",""), head=el("h3",n+". "+title), why=p("","sk-why"), body=el("div","");
    section.className="lv-card";head.id=box.id+"-step-"+n;section.setAttribute("aria-labelledby",head.id);
    section.append(head,why,body);box.append(section);
    return {section,body,
      lock(reason){put(why,reason);body.inert=!!reason;body.hidden=!!reason;},
      focus(){head.tabIndex=-1;head.focus({preventScroll:true});
        section.scrollIntoView({block:"start",behavior:matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth"});}};
  }
  function fields(...labels){const d=el("div","");d.className="sk-fields";d.append(...labels);return d;}
  function field(text,input){const l=el("label",text);l.append(input);return l;}
  function number(value,min,max,step=1){
    const i=el("input","");i.type="number";i.min=min;i.max=max;i.step=step;i.inputMode="decimal";
    if(value!==null)i.value=value;
    return i;
  }
  function select(options){const s=el("select","");for(const [value,text] of options){const o=el("option",text);o.value=value;s.append(o);}return s;}
  function check(text,on,type="checkbox"){
    const l=el("label",""),i=el("input","");i.type=type;i.checked=on;l.className="sk-choice";l.append(i,text);
    return {label:l,input:i};
  }
  /* A big button with its own message line. work may return a sentence for the line. */
  function button(text,work,primary=false){
    const box=el("div",""),b=el("button",text),line=p("");
    b.className="big"+(primary?" primary":"");line.setAttribute("role","status");
    const row=el("div","");row.className="controls";row.append(b);box.append(row,line);
    const say=(message,name="")=>{line.className=name;put(line,message);};
    b.onclick=async()=>{
      if(b.disabled)return;
      b.disabled=true;b.setAttribute("aria-busy","true");say("Working. This can take a few seconds.");
      try{say(await work(say)||"","sk-good");}
      catch(e){say(e.name==="TimeoutError"?"No answer. Try again.":e.message,"sk-bad");}
      finally{b.removeAttribute("aria-busy");b.disabled=!!box.off;}
    };
    return Object.assign(box,{button:b,say,enable(on){box.off=!on;if(!b.hasAttribute("aria-busy"))b.disabled=!on;}});
  }
  function small(text,work,label){const b=el("button",text);b.onclick=work;if(label)b.setAttribute("aria-label",label);return b;}
  function list(items,name=""){const u=el("ul","");u.className=name;u.append(...items.map(t=>el("li",t)));return u;}

  /* Pictures from a shop route. The page may not load blob: addresses, so they are drawn directly. */
  async function reply(route,data){
    const r=await fetch("/api/shop/"+route,{method:"POST",cache:"no-store",signal:AbortSignal.timeout(30000),
      headers:{"X-Laserbox-Session":session.session},body:JSON.stringify(data)});
    if(!r.ok)throw Error((await r.json()).error||"No answer.");
    return r.blob();
  }
  function bed(box,label,waiting){
    const frame=el("div",""),canvas=el("canvas",""),empty=p("","sk-empty");
    frame.className="lv-bed";canvas.setAttribute("role","img");canvas.setAttribute("aria-label",label);
    frame.append(canvas,empty);box.append(frame);
    const view=bedView(canvas,empty);
    let image=null,draw=null;
    const paint=()=>view.overlay(image||draw?c=>{if(image)c.drawImage(image,0,0,bedView.WIDTH,bedView.HEIGHT);draw?.(c);}:null);
    view.clear(waiting);
    return {canvas,
      load:mm=>{image=null;return view.load(bedView.cameraUrl(mm));},
      onpoint:view.onpoint,
      over(next){draw=next;paint();},
      clear(text){image=draw=null;view.overlay(null);view.clear(text);},
      async photo(route,data){image=await createImageBitmap(await reply(route,data));paint();}};
  }
  async function download(route,data,name){
    const a=el("a","");a.href=URL.createObjectURL(await reply(route,data));a.download=name;a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),5000);
  }
  /* Everything drawn on a photo has a white edge, so it reads on light and dark material. */
  function stroke(c,points,colour,{closed=false,width=.8,dash=[]}={}){
    if(points.length<2)return;
    const path=new Path2D();
    points.forEach(([x,y],i)=>i?path.lineTo(x,y):path.moveTo(x,y));
    if(closed)path.closePath();
    c.lineJoin=c.lineCap="round";c.setLineDash(dash);
    c.lineWidth=width+1;c.strokeStyle="#ffffffc0";c.stroke(path);
    c.lineWidth=width;c.strokeStyle=colour;c.stroke(path);c.setLineDash([]);
  }
  function ring(c,x,y,r,colour,dash=[]){
    const points=Array.from({length:33},(_,i)=>[x+r*Math.cos(i*Math.PI/16),y+r*Math.sin(i*Math.PI/16)]);
    stroke(c,points,colour,{dash});
  }
  function tag(c,text,x,y,colour="#173a36"){
    c.font="600 7px sans-serif";c.textAlign="center";c.textBaseline="middle";
    c.lineWidth=2.2;c.lineJoin="round";c.strokeStyle="#fff";c.strokeText(text,x,y);c.fillStyle=colour;c.fillText(text,x,y);
  }

  // ------------------------------------------------ design file, colours and LightBurn
  const base64=file=>new Promise((good,bad)=>{
    const r=new FileReader();r.onload=()=>good(r.result.slice(r.result.indexOf(",")+1));
    r.onerror=()=>bad(Error("The file could not be read."));r.readAsDataURL(file);
  });
  /* SVG chooser with one checkbox per line colour. inspect(svg) asks the server, changed() follows any change. */
  function design(box,inspect,changed){
    const input=el("input",""),say=p(""),colours=el("div","");
    input.type="file";input.accept=".svg,image/svg+xml";say.setAttribute("role","status");
    box.append(field("Design file (SVG)",input),say,colours);
    const self={name:"",svg:null,found:null,ready:false,
      /* null means every line. */
      get colours(){const on=self.boxes.filter(b=>b.input.checked).map(b=>b.colour);return on.length?on:null;},boxes:[]};
    function settle(){self.ready=!!self.found&&(self.found.whole||!!self.colours);changed();}
    input.onchange=async()=>{
      const file=input.files[0];
      Object.assign(self,{svg:null,found:null,ready:false,boxes:[]});colours.replaceChildren();
      if(!file)return put(say,""),changed();
      put(say,"Reading the design.");say.className="";
      try{
        if(file.size>8*1024*1024)throw Error("Choose an SVG file up to 8 MB.");
        const svg=await base64(file),found=await inspect(svg);
        if(input.files[0]!==file)return;
        Object.assign(self,{svg,found,name:file.name.replace(/\.svg$/i,"")});
        say.className="sk-good";
        put(say,"Read "+file.name+(found.size?", "+found.size[0]+" x "+found.size[1]+" mm.":"."));
        const red=found.colours.some(k=>k.colour==="#ff0000");
        if(found.colours.length){
          colours.append(p(found.whole?"Which lines should the laser follow? With no box ticked, it follows every line and shape.":
            "Which lines should the laser follow? The rest of the drawing is not cut.","sk-why"));
          for(const k of found.colours){
            const row=check("",red?k.colour==="#ff0000":found.colours.length===1),swatch=el("span","");
            swatch.className="sk-swatch";swatch.style.background=k.colour;
            row.label.append(swatch,k.colour+" · "+k.shapes+(k.shapes===1?" line or shape":" lines or shapes"));
            row.input.onchange=settle;self.boxes.push({colour:k.colour,input:row.input});colours.append(row.label);
          }
        }
      }catch(e){say.className="sk-bad";put(say,e.message);}
      settle();
    };
    return self;
  }
  /* What follows a confirmed placement. tool is the route prefix, photo() the id of the confirmed photo. */
  function lightburn(box,tool,photo){
    let done=null;
    const send=button("Put it in LightBurn",async()=>{
      const r=await shop.call(tool+"/lightburn",{photo:photo()});
      send.enable(false);again.hidden=false;
      return "Imported in the right place. Do not move, scale or centre it."+
        (r.others?" LightBurn already held "+r.others+" other shape"+(r.others===1?"":"s")+". They will be cut too unless you delete them.":"");
    },true);
    const again=small("Import it again",async()=>{
      if(!window.confirm("Delete the first copy in LightBurn before you import again. Otherwise it is cut twice. Import now?"))return;
      try{await shop.call(tool+"/lightburn",{photo:photo(),again:true});send.say("Imported again.","sk-good");}
      catch(e){send.say(e.message,"sk-bad");}
    });
    const save=button("Save the file instead",async()=>{await download(tool+"/file",{photo:photo()},done.file);return "Saved as "+done.file+".";});
    const test=button("Check the waiting job",async say=>{
      const r=await shop.call(tool+"/check",{photo:photo()},35000);
      if(!r.ok)throw Error(r.reason);
      return r.outline_only?"The laser-off outline is in the right place, within "+Math.max(.1,num(r.difference_mm))+" mm. The real job still has to be sent and checked.":
        "The job is in the right place, within "+Math.max(.1,num(r.difference_mm))+" mm. Close the lid and press the button on the Laserbox.";
    },true);
    const hand=el("details","");hand.append(el("summary","Place it by hand"));
    box.append(send,again,save,hand,el("h4","Before you press the button on the Laserbox"),
      p("Set the power and speed of each layer in LightBurn, then press Start there. The job waits on the Laserbox. Check it here first."),test);
    return {show(found){
      done=found;again.hidden=true;send.enable(true);for(const b of [send,save,test])b.say("");
      hand.replaceChildren(el("summary","Place it by hand"),list([...found.steps,...found.requires]));
    }};
  }
  return {num,p,put,open,step,fields,field,number,select,check,button,small,list,bed,download,stroke,ring,tag,design,lightburn};
})();
