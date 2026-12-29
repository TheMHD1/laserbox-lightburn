"use strict";
/* Water temperature, condensation and service reminders. Routes in laserbox/shop/web_tubecare.py.
   The dashboard keeps watching by itself. This page only shows the report. */
(()=>{
  let visible=false,timer=null,serial=0,draw=null,last=null,told=new Set();
  const page={id:"tubecare",title:"Tube care",show(now){visible=now;if(now)poll();},build};
  shop.register(page);

  function take(r){
    last=r;
    const urgent=(r.report?.messages||[]).filter(m=>m.level==="urgent"),level=r.report?.level;
    page.tab.textContent=page.title+(level==="urgent"?": urgent":level==="warning"?": warning":"");
    for(const m of urgent)if(!told.has(m.id))announce("Tube care. "+m.title+" See Shop, Tube care.");
    told=new Set(urgent.map(m=>m.id));
    draw?.(r);
  }
  /* Also while another page is open, so that an urgent warning is seen. */
  async function poll(){
    const mine=++serial;clearTimeout(timer);
    let next=null;
    try{next=await shop.call("tubecare/report");}
    catch(e){next={ready:true,report:null,driver:false,error:"The dashboard did not answer. "+e.message};}
    if(mine!==serial)return;
    take(next);
    if(next.ready)timer=setTimeout(poll,visible?10000:30000);
  }
  poll();

  function build(box){
    const k=shopKit,num=k.num,when=unix=>new Date(unix*1000).toLocaleString([], {dateStyle:"medium",timeStyle:"short"});
    box.classList.add("sk");
    box.append(el("h2","Tube care"),k.p("The laser tube is cooled with water. This page reads the water temperature, warns you, and says what it could not check. It cannot stop a job.","sk-lead"));
    const absent=k.p("","sk-warn"),work=el("div","");box.append(absent,work);

    const one=k.step(work,1,"What to do now");
    const verdict=k.p("","sk-lead"),messages=el("div",""),missing=el("div",""),note=k.p("","sk-why"),seen=k.p("");
    verdict.setAttribute("role","status");one.body.append(verdict,messages,missing,note,seen);

    const two=k.step(work,2,"Enter the room air");
    const temp=k.number(null,-40,50,.1),wet=k.number(null,1,100,1),room=k.p("");
    /* Sending a change stops a slower, older report from replacing its answer. */
    async function change(route,data,text){const r=await shop.call("tubecare/"+route,data);++serial;clearTimeout(timer);fill(r.settings);take(r);timer=setTimeout(poll,10000);return text;}
    const setRoom=k.button("Save the room reading",()=>{
      if(temp.value===""||wet.value==="")throw Error("Type both numbers.");
      return change("room",{temp_c:temp.value,humidity_pct:wet.value},"Saved.");
    },true);
    two.body.append(k.p("In warm, damp air water can collect on a cold tube. Read both numbers from a room thermometer with a humidity display."),
      k.fields(k.field("Room temperature, °C",temp),k.field("Room humidity, %",wet)),setRoom,room);

    const three=k.step(work,3,"Choose your limits");
    const list=el("div",""),inputs={};
    const save=k.button("Save the limits",()=>change("save",{changes:Object.fromEntries(Object.entries(inputs).map(([key,i])=>[key,i.value]))},"Saved."),true);
    three.body.append(k.p("Empty fields are not checked, except the water temperature, which then uses the figures from the machine's manual."),list,save);

    const four=k.step(work,4,"Regular service");
    const rows=el("ul",""),none=k.p("No reminders yet."),name=el("input",""),every=k.number(null,.1,100000,.1),said=k.p("");
    rows.className="sk-rows";name.maxLength=80;said.setAttribute("role","status");
    const add=k.button("Add a reminder",async()=>{
      const text=await change("service",{label:name.value,every_h:every.value,id:null},"Added. Press Done now if you have just done it.");
      name.value=every.value="";return text;
    });
    four.body.append(k.p("Reminders count the machine's job hours. There is no built-in schedule. Use the figures from your supplier."),none,rows,said,
      k.fields(k.field("What to do, for example Change the water",name),k.field("Every how many job hours",every)),add);

    async function act(route,data,text){said.className="sk-good";try{k.put(said,await change(route,data,text));}catch(e){said.className="sk-bad";k.put(said,e.message);}}
    function services(items){
      none.hidden=items.length>0;
      const key=JSON.stringify(items.map(s=>[s.id,s.label,s.every_h,s.done_unix,s.due,s.why,s.hours_left==null?null:num(s.hours_left)]));
      if(rows.dataset.key===key)return;                              // keep the keyboard focus while nothing changed
      rows.dataset.key=key;
      rows.replaceChildren(...items.map(s=>{
        const li=el("li",""),text=el("span","");
        text.append(el("strong",s.label),k.p((s.due?"Due now. ":"")+(s.why||(s.due?num(s.hours_since)+" job hours since the last time.":num(s.hours_left)+" job hours left."))+
          (s.every_h?" Every "+s.every_h+" job hours.":"")+(s.done_unix?" Last done "+when(s.done_unix)+".":""),s.due?"sk-warn":""));
        li.append(text,k.small("Done now",()=>act("done",{id:s.id},s.label+" is marked as done."),s.label+", done now"),
          k.small("Remove",()=>{if(confirm("Remove the reminder “"+s.label+"”?"))act("remove",{id:s.id},"Removed.");},"Remove "+s.label));
        return li;
      }));
    }
    function fill(s){
      if(!list.childNodes.length)for(const f of s.fields){
        const i=k.number(null,f.low,f.high,"any"),l=k.field(f.label+", "+f.unit,i),hint=k.p(f.hint);
        i.id="tubecare-"+f.key;hint.id=i.id+"-hint";i.setAttribute("aria-describedby",hint.id);
        inputs[f.key]=i;list.append(k.fields(l),hint);
      }
      for(const key in inputs)if(document.activeElement!==inputs[key])inputs[key].value=s.values[key]??"";
    }
    draw=r=>{
      k.put(absent,r.ready?"":"This needs the installed program, because it saves files.");work.hidden=!r.ready;
      if(!r.ready)return;
      const q=r.report;
      if(!q){
        verdict.className="sk-bad";k.put(verdict,"Nothing is being checked. "+r.error);
        messages.replaceChildren();missing.replaceChildren();k.put(note,"");k.put(seen,"");return;
      }
      verdict.className={urgent:"sk-bad",warning:"sk-warn"}[q.level]||"sk-lead";
      k.put(verdict,(q.level==="urgent"?"Urgent. ":"")+q.summary);
      messages.replaceChildren(...q.messages.map(m=>{
        const d=el("div","");d.className="lv-card";
        const link=/^https:\/\//.test(m.source.ref);
        d.append(el("strong",({urgent:"Urgent: ",warning:"Warning: ",info:"Reminder: "})[m.level]+m.title),k.p(m.text),k.p(m.do,"sk-lead"),
          k.p("Source: "+(link?"xTool support page, "+m.source.ref:m.source.ref)));
        return d;
      }));
      missing.replaceChildren(...(q.not_checked.length?[k.p("Not checked:","sk-why"),k.list(q.not_checked.map(n=>n.label+". "+n.why))]:[]));
      k.put(note,q.note);
      const w=q.water,d=q.dew_point;
      k.put(seen,(r.driver?"":"The live driver does not answer, so there are no readings. ")+"Water: "+(w.c===null?"unknown":num(w.c)+" °C")+
        ". Limits: "+w.limits.low.c+" to "+w.limits.high.c+" °C."+(d.c===null?"":" Water collects from the room air at "+num(d.c)+" °C and below.")+
        " Looked at "+new Date(q.unix*1000).toLocaleTimeString()+".");
      k.put(room,d.room?"Last entry: "+d.room.temp_c+" °C and "+d.room.humidity_pct+" %, "+when(d.room.unix)+"."+(d.room.expired?" It is too old to use.":""):"No room reading yet.");
      services(q.service);
    };
    if(last)draw(last);
    shop.call("tubecare/settings").then(fill).catch(e=>{if(last?.ready!==false)save.say(e.message,"sk-bad");});
  }
})();
