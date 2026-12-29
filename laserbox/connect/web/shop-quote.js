"use strict";
/* Quotes from your own rates. Routes in laserbox/shop/web_quote.py.
   Money arrives as finished text and is shown as it is. Nothing is calculated here. */
shop.register({id:"quote",title:"Quotes",
  build(box){
    const k=shopKit,call=(name,data,ms)=>shop.call("quote/"+name,data,ms);
    const day=unix=>new Date(unix*1000).toLocaleDateString([], {dateStyle:"medium"});
    const top=el("div","");box.classList.add("sk");
    box.append(el("h2","Quotes"),k.p("Work out a price from your own rates, save it, and make a page for the customer.","sk-lead"),top);
    const absent=k.p("","sk-warn"),tabs=el("div",""),views={},buttons={};
    tabs.className="switches";tabs.style.marginTop="14px";tabs.setAttribute("role","group");tabs.setAttribute("aria-label","Quotes");top.append(absent,tabs);
    for(const [id,text] of [["list","My quotes"],["edit","Quote"],["rates","My rates"]]){
      const v=el("div",""),b=k.small(text,()=>go(id));
      v.id="quote-"+id;views[id]=v;buttons[id]=b;tabs.append(b);box.append(v);
    }
    function go(id){for(const n in views){views[n].hidden=n!==id;buttons[n].setAttribute("aria-pressed",String(n===id));}}
    const text=(value="",max=120)=>{const i=el("input","");i.maxLength=max;i.value=value;return i;};
    const money=()=>{const i=text("",20);i.inputMode="decimal";i.size=10;return i;};
    const area=(max,rows)=>{const t=el("textarea","");t.maxLength=max;t.rows=rows;Object.assign(t.style,{display:"block",width:"100%",maxWidth:"520px",marginTop:"5px",padding:"10px",font:"inherit",border:"1px solid #cfd9d2",borderRadius:"7px"});return t;};
    const lined=(label,input)=>{const f=k.fields(k.field(label,input));f.firstChild.style.flex="1";return f;};
    let rates=null,saved=null,dirty=false,keepTime=false,serial=0,timer=null;

    // ============================================================== my quotes
    const fill=el("div",""),none=k.p("","sk-lead"),rows=el("ul",""),told=k.p("");
    rows.className="sk-rows";told.setAttribute("role","status");const start=k.small("New quote",()=>fresh()),startRow=el("div","");start.className="big primary";startRow.className="controls";startRow.append(start);
    views.list.append(fill,startRow,told,none,rows);
    function askRates(host){
      host.replaceChildren();
      if(!rates?.fill_in.length)return;
      host.append(k.p("Fill in your rates. No price can be worked out until you do. Still empty: "+rates.fill_in.join(", ")+".","sk-warn"));
      if(views.rates.hidden){const b=k.small("Fill in my rates",()=>{go("rates");shopName.focus();}),c=el("div","");b.className="big primary";c.className="controls";c.append(b);host.append(c);}
    }
    async function load(){
      try{
        const s=await call("start");
        k.put(absent,s.ready?"":"This needs the installed program, because it saves files.");
        for(const id in buttons)buttons[id].disabled=!s.ready;
        if(!s.ready)return;
        if(!rates)setRates(s.settings);                              // never over something being typed
        rows.replaceChildren(...s.quotes.map(q=>{
          const li=el("li",""),t=el("span","");
          t.append(el("strong",q.title||"Untitled"),k.p([q.customer,q.id,day(q.updated_unix),q.quantity+(q.quantity===1?" piece":" pieces")].filter(Boolean).join(" · ")),
            k.p(!q.ready?"Not finished":q.total!==null?q.total+" "+q.currency+" with tax":q.subtotal+" "+q.currency+" before tax"));
          li.append(t,k.small("Open",()=>open(q.id),"Open "+(q.title||q.id)),k.small("Delete",()=>remove(q),"Delete "+(q.title||q.id)));return li;
        }));
        k.put(none,s.quotes.length?"":"No quotes yet. Press New quote to make the first one.");
        if(s.damaged){told.className="sk-bad";k.put(told,s.damaged+" saved quote"+(s.damaged===1?"":"s")+" cannot be read. The files were left as they are.");}
      }catch(e){told.className="sk-bad";k.put(told,e.message);}
    }
    async function remove(q){
      if(!confirm("Delete the quote “"+(q.title||q.id)+"”? This cannot be undone."))return;
      try{await call("delete",{quote:q.id});told.className="sk-good";k.put(told,"Deleted.");if(saved?.id===q.id)show(null);}
      catch(e){told.className="sk-bad";k.put(told,e.message);}
      load();
    }
    const leave=()=>!dirty||confirm("Leave the quote you are working on? Your last changes are not saved.");
    async function open(id){
      if(!leave())return;
      try{show(await call("get",{quote:id}));go("edit");one.focus();}
      catch(e){told.className="sk-bad";k.put(told,e.message);}
    }

    // =============================================================== my rates
    const todo=el("div",""),r1=k.step(views.rates,1,"Your shop"),r2=k.step(views.rates,2,"What your time costs"),
      r3=k.step(views.rates,3,"What you add"),r4=k.step(views.rates,4,"Tax"),r5=k.step(views.rates,5,"Materials"),r6=k.step(views.rates,6,"Save");
    views.rates.prepend(todo);
    const shopName=text("",80),details=area(200,3),currency=el("select","");
    r1.body.append(k.fields(k.field("Shop name (printed on the quote)",shopName),k.field("Currency",currency)),lined("Address, phone or tax number (optional)",details));
    const machine=money(),labour=money();
    r2.body.append(k.fields(k.field("One hour of laser time",machine),k.field("One hour of your own time",labour)));
    const setup=money(),least=money(),method=k.select([["markup","Markup: a percentage of your cost"],["margin","Margin: a percentage of the price"]]),percent=money(),waste=money();
    r3.body.append(k.p("Type 0 where you charge nothing. An empty field counts as not decided."),
      k.fields(k.field("Setup fee for each order",setup),k.field("Smallest amount you charge",least)),
      k.fields(k.field("Markup or margin",method),k.field("Percent",percent)),k.p("With costs of 72.00, a markup of 40 % gives 100.80 and a margin of 40 % gives 120.00."),
      k.fields(k.field("Material waste, percent (when you charge by area)",waste)));
    const taxKinds=[["later","I have not decided yet. Prices are shown before tax."],["none","I do not charge tax."],["some","I charge this tax:"]].map(([value,t],i)=>{
      const c=k.check(t,!i,"radio");c.input.name="quote-tax";c.input.value=value;c.input.onchange=()=>{taxRows.hidden=!taxKinds[2].input.checked;};return c;});
    const taxes=Array.from({length:4},()=>[text("",30),money()]),taxRows=el("div","");
    taxes.forEach(([name,pc],i)=>taxRows.append(k.fields(k.field("Tax "+(i+1)+", name",name),k.field("Percent",pc))));
    r4.body.append(...taxKinds.map(c=>c.label),taxRows);
    const sheets=el("div",""),noSheets=k.p("No materials yet. You only need them when you supply the material.");
    let stock=[];
    const addSheet=k.small("Add a material",()=>{sheet({});stock.at(-1).name.focus();}),addRow=el("div","");addRow.className="controls";addRow.append(addSheet);
    r5.body.append(noSheets,sheets,addRow);
    function sheet(m){
      const f=el("fieldset",""),it={id:m.id,name:text(m.name,80),thickness_mm:money(),sheet_width_mm:money(),sheet_height_mm:money(),sheet_price:money()};
      Object.assign(f.style,{border:"1px solid #dee4df",borderRadius:"9px",margin:"12px 0 0",padding:"4px 14px 14px"});
      for(const key of ["thickness_mm","sheet_width_mm","sheet_height_mm","sheet_price"])it[key].value=m[key]??"";
      const away=k.small("Remove",()=>{stock=stock.filter(x=>x!==it);f.remove();noSheets.hidden=stock.length>0;addSheet.focus();},"Remove this material");
      f.append(k.fields(k.field("Name",it.name),k.field("Thickness, mm",it.thickness_mm),k.field("Sheet width, mm",it.sheet_width_mm),
        k.field("Sheet height, mm",it.sheet_height_mm),k.field("Price you pay for a sheet",it.sheet_price),away));
      stock.push(it);sheets.append(f);noSheets.hidden=true;
    }
    const keepRates=k.button("Save my rates",async()=>{
      const list=taxes.filter(([n,p])=>n.value.trim()||p.value.trim()).map(([n,p])=>({name:n.value,percent:p.value}));
      if(taxKinds[2].input.checked&&!list.length)throw Error("Type the name and percentage of the tax, or choose another answer.");
      setRates(await call("settings",{changes:{shop_name:shopName.value,shop_details:details.value,currency:currency.value,
        machine_rate_per_h:machine.value,labour_rate_per_h:labour.value,setup_fee:setup.value,minimum_charge:least.value,
        pricing:{method:method.value,percent:percent.value},waste_percent:waste.value,
        taxes:taxKinds[0].input.checked?null:taxKinds[1].input.checked?[]:list,
        materials:stock.map(m=>({...(m.id?{id:m.id}:{}),...Object.fromEntries(["name","thickness_mm","sheet_width_mm","sheet_height_mm","sheet_price"].map(key=>[key,m[key].value]))}))}}));
      reprice();
      return rates.fill_in.length?"Saved. Still empty: "+rates.fill_in.join(", ")+".":"Saved. New prices use these rates. Saved quotes keep their old price until you save them again.";
    },true);
    r6.body.append(keepRates);
    function setRates(s){
      rates=s;const v=s.values;
      currency.replaceChildren(...s.currencies.map(c=>{const o=el("option",c);o.value=c;return o;}));
      for(const [input,key] of [[shopName,"shop_name"],[details,"shop_details"],[currency,"currency"],[machine,"machine_rate_per_h"],[labour,"labour_rate_per_h"],
        [setup,"setup_fee"],[least,"minimum_charge"],[waste,"waste_percent"]])input.value=v[key]??"";
      method.value=v.pricing?.method||"markup";percent.value=v.pricing?.percent??"";
      taxKinds[v.taxes===null?0:v.taxes.length?2:1].input.checked=true;taxRows.hidden=!v.taxes?.length;
      taxes.forEach(([n,p],i)=>{n.value=v.taxes?.[i]?.name??"";p.value=v.taxes?.[i]?.percent??"";});
      stock=[];sheets.replaceChildren();noSheets.hidden=v.materials.length>0;v.materials.forEach(sheet);
      const old=material.value;
      material.replaceChildren(...[{id:"",name:v.materials.length?"Choose":"None saved yet. Add one under My rates"},...v.materials].map(m=>{
        const o=el("option",m.name+(m.thickness_mm?", "+m.thickness_mm+" mm":""));o.value=m.id;return o;}));
      if(v.materials.some(m=>m.id===old))material.value=old;
      askRates(fill);askRates(todo);
    }

    // =============================================================== one quote
    const which=k.p("","sk-why"),another=k.small("Start a new quote",()=>fresh()),anotherRow=el("div","");anotherRow.className="controls";anotherRow.append(another);
    views.edit.append(which,anotherRow);
    const one=k.step(views.edit,1,"The order"),two=k.step(views.edit,2,"Laser time"),three=k.step(views.edit,3,"Material"),
      four=k.step(views.edit,4,"Your own time"),five=k.step(views.edit,5,"The price"),six=k.step(views.edit,6,"Save it"),seven=k.step(views.edit,7,"For the customer"),
      eight=k.step(views.edit,8,"After the job (optional)");
    const name=text(),customer=text(),count=k.number(1,1,100000),notes=area(400,3);
    one.body.append(k.fields(k.field("What is it?",name),k.field("Customer (optional)",customer),k.field("How many pieces",count)),lined("Note for the customer (optional)",notes));

    const min=money(),sec=money(),per=k.number(1,1,100000),origin=k.p("");
    const file=el("input",""),fileMm=k.number(3,0,20,.1),fromFile=el("details","");
    file.type="file";file.accept=".nc,.gc,.gcode,.gco,.tap";
    const read=k.button("Read the time",async()=>{
      const f=file.files[0];
      if(!f)throw Error("Choose a G-code file first.");
      if(f.size>15*1024*1024)throw Error("Choose a file under 15 MB.");
      const r=await call("estimate",{gcode:await f.text(),thickness:fileMm.valueAsNumber},30000);
      min.value=r.minutes;sec.value=r.seconds;typed();
      return "About "+r.text+" for one run. This is an estimate. Nothing was sent to the laser.";
    });
    fromFile.append(el("summary","Read it from a LightBurn file"),k.p("In LightBurn, choose Save GCode. Then choose that file here."),k.fields(k.field("G-code file",file),k.field("Material thickness, mm",fileMm)),read);
    two.body.append(k.fields(k.field("Minutes for one run",min),k.field("Seconds",sec),k.field("Pieces made in one run",per)),origin,fromFile);

    const uses=[["none","No charge. The customer brings it, or it costs nothing."],["area","By area: only what each piece uses"],["sheet","By whole sheets"]].map(([value,t])=>{
      const c=k.check(t,false,"radio");c.input.name="quote-material";c.input.value=value;c.input.onchange=()=>{useShown();change();};return c;});
    const material=el("select",""),pw=money(),ph=money(),fits=k.number(null,1,100000);
    const matBox=k.fields(k.field("Material",material)),areaBox=k.fields(k.field("Width of one piece, mm",pw),k.field("Height of one piece, mm",ph)),sheetBox=k.fields(k.field("Pieces from one sheet",fits));
    three.body.append(...uses.map(c=>c.label),matBox,areaBox,sheetBox);
    const use=()=>uses.find(c=>c.input.checked)?.input.value||null;
    function useShown(){const u=use();matBox.hidden=!u||u==="none";areaBox.hidden=u!=="area";sheetBox.hidden=u!=="sheet";}

    const once=money(),each=money();
    four.body.append(k.p("Type 0 when there is none."),k.fields(k.field("Minutes once for the whole order",once),k.field("Minutes for every piece",each)));

    const want=el("div",""),need=el("div",""),total=k.p("","sk-lead"),costs=el("dl",""),sums=el("dl","");
    costs.style.marginTop=sums.style.marginTop="14px";
    total.setAttribute("role","status");five.body.append(want,need,total,costs,sums);
    /* The answer replaces the form, so nothing may be typed while it is on its way. */
    async function still(work){
      const back=document.activeElement;views.edit.inert=true;
      try{return await work();}finally{views.edit.inert=false;back?.focus?.({preventScroll:true});}
    }
    const keep=k.button("Save the quote",async()=>{
      const q=await still(()=>call("save",{spec:spec(),quote:saved?.id??null}));
      show(q);load();
      return "Saved as "+q.id+".";
    },true);
    six.body.append(keep);
    const page=k.button("Save the customer's page",async()=>{
      const r=await call("page",{quote:saved.id}),a=el("a","");
      a.href=URL.createObjectURL(new Blob([r.html],{type:"text/html"}));a.download=r.name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000);
      return "Saved as “"+r.name+"”. Open it to print or send it.";
    },true);
    const pageWhy=k.p("");seven.body.append(k.p("One page with prices only. Your costs, rates and profit are not on it."),pageWhy,page);

    const done=el("select",""),doneWhy=k.p("","sk-good"),jobs=k.button("Show finished jobs",async()=>{
      const r=await call("jobs");
      done.replaceChildren(...r.jobs.map(j=>{const o=el("option",j.name+" · "+(j.sent_unix?day(j.sent_unix)+" · ":"")+"took "+j.took);o.value=j.id;return o;}));
      doneRow.hidden=measure.hidden=!r.jobs.length;
      return r.jobs.length?"Choose the job that made this order.":r.driver?"No finished job has a measured time yet.":"The live driver does not answer, so there is no list of jobs.";
    });
    doneWhy.setAttribute("role","status");
    const doneRow=k.fields(k.field("Finished job",done)),measure=k.button("Use its measured time",async()=>{
      const q=await still(()=>call("measured",{quote:saved.id,job:done.value})),c=q.change;
      show(q);load();
      k.put(doneWhy,c.difference===null?"The measured time is now in the quote.":"The price before tax was "+c.subtotal_before+" and is now "+c.subtotal_now+" "+q.result.currency+".");
    },true);
    eight.body.append(k.p("The estimate can be off. When the job is finished, you can put its real time into this quote. The rates saved with the quote stay the same."),jobs,doneRow,measure,doneWhy);

    function spec(){
      const u=use();
      return {title:name.value,customer:customer.value,notes:notes.value,quantity:count.valueAsNumber,
        machine:{pieces_per_run:per.valueAsNumber,...(keepTime?{keep:true}:{minutes:min.value,seconds:sec.value})},
        material:{use:u,...(u&&u!=="none"&&material.value?{material_id:material.value}:{}),...(u==="area"?{piece_width_mm:pw.value,piece_height_mm:ph.value}:{}),
          ...(u==="sheet"&&fits.value!==""?{pieces_per_sheet:fits.valueAsNumber}:{})},
        labour:{once_minutes:once.value,per_piece_minutes:each.value}};
    }
    function typed(){keepTime=false;k.put(origin,"");change();}
    function change(){dirty=true;keep.say("");gates();clearTimeout(timer);timer=setTimeout(reprice,350);}
    async function reprice(){
      const mine=++serial;
      try{const r=await call("price",{spec:spec(),quote:saved?.id??null});if(mine===serial)draw(r);}
      catch(e){if(mine===serial){costs.replaceChildren();sums.replaceChildren();need.replaceChildren();askRates(want);total.className="sk-bad";k.put(total,e.message);}}
    }
    const pairs=(list,rows)=>list.replaceChildren(...rows.flatMap(([a,b])=>[el("dt",a),el("dd",b)]));
    function draw(r){
      const t=r.totals,cash=v=>v===null?"not known yet":v+" "+r.currency;
      askRates(want);
      if(!want.childNodes.length&&r.missing_rates.length)want.append(k.p("Fill in your rates. "+r.missing_rates.join(" "),"sk-warn"));
      need.replaceChildren(...(r.missing_here.length?[k.p("Still needed for this quote:","sk-why"),k.list(r.missing_here)]:[]));
      total.className="sk-lead";
      k.put(total,!r.ready?"No price yet.":t.total!==null?"Total "+cash(t.total)+(t.taxes.length?" with tax.":". No tax is charged."):"Total "+cash(t.subtotal)+" before tax. Tax is not set.");
      pairs(costs,r.costs.map(c=>["Your cost: "+c.label+" ("+c.detail+")",cash(c.amount)]));
      pairs(sums,!r.ready?[]:[["Your cost in all",cash(t.cost)],["Setup and one-off work",cash(t.one_off_price)],["The pieces",cash(t.pieces_price)],
        ["Added to reach your smallest amount",cash(t.minimum_added)],["Price before tax",cash(t.subtotal)],...(t.taxes||[]).map(x=>[x.name+" "+x.percent+" %",cash(x.amount)]),
        ["For each piece, before tax",cash(t.each)],["Left for you",cash(t.profit)+(t.result_margin_percent===null?"":", "+t.result_margin_percent+" % of the price")]]);
    }
    function gates(){
      seven.lock(!saved?"Save the quote first.":dirty?"Save your changes first.":"");
      eight.lock(!saved?"Save the quote first.":dirty?"Save your changes first.":"");
      const why=!saved?"":!saved.result.ready?"The quote is not finished. Step 5 says what is missing.":saved.settings.shop_name?"":"Type your shop name under My rates, then save the quote again.";
      k.put(pageWhy,why);page.enable(!why);
      k.put(which,(saved?"Quote "+saved.id:"New quote")+(dirty?", with changes that are not saved yet":saved?", saved":""));
    }
    function show(q){
      const s=q?.spec,m=s?.material;saved=q||null;dirty=false;keepTime=!!q&&s.machine.seconds!==null;++serial;clearTimeout(timer);
      name.value=s?.title??"";customer.value=s?.customer??"";notes.value=s?.notes??"";count.value=s?.quantity??1;
      min.value=q?.time.minutes??"";sec.value=q?.time.seconds??"";per.value=s?.machine.pieces_per_run??1;
      k.put(origin,!keepTime?"":s.machine.basis==="measured"?"Measured on the finished job “"+(s.machine.job_name||s.machine.job_id||"Untitled")+"”.":"This time is an estimate.");
      for(const c of uses)c.input.checked=c.input.value===m?.use;
      material.value=[...material.options].some(o=>o.value===m?.material_id)?m.material_id:"";pw.value=m?.piece_width_mm??"";ph.value=m?.piece_height_mm??"";fits.value=m?.pieces_per_sheet??"";
      once.value=s?.labour.once_minutes??"";each.value=s?.labour.per_piece_minutes??"";
      doneRow.hidden=measure.hidden=true;done.replaceChildren();jobs.say("");k.put(doneWhy,"");page.say("");useShown();gates();
      if(q)draw(q.result);
    }
    function fresh(){
      if(!leave())return;
      show(null);keep.say("");go("edit");reprice();name.focus();
    }
    for(const i of [name,customer,notes,count,per,pw,ph,fits,once,each])i.addEventListener("input",change);
    for(const i of [min,sec])i.addEventListener("input",typed);
    material.onchange=change;
    show(null);go("list");load();
  }});
