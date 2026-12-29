#!/usr/bin/env node
/* Camera matching, print and cut, and loose blanks in a real browser, with fake photos.
   Run from the project root like tests/check_dashboard.js. SHOTS=DIR also saves pictures. */
"use strict";
const assert=require("node:assert/strict");
const {spawn}=require("node:child_process");
const {once}=require("node:events");
const {resolve}=require("node:path");
const {createInterface}=require("node:readline");
const {chromium}=require("playwright");

const root=resolve(__dirname,"..");
const LABEL='<svg xmlns="http://www.w3.org/2000/svg" width="90mm" height="60mm" viewBox="0 0 90 60">'+
  '<circle cx="45" cy="30" r="18" fill="#2244cc"/><text x="20" y="20">Hi</text>'+
  '<rect fill="none" stroke="#f00" x="5" y="5" width="80" height="50" rx="6"/></svg>';
const TAG='<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="10mm" viewBox="0 0 20 10">'+
  '<rect x="1" y="1" width="18" height="8" fill="none" stroke="#ff0000"/><path d="M3 3h4" fill="none" stroke="#0000ff"/></svg>';
const svg=(name,text)=>({name,mimeType:"image/svg+xml",buffer:Buffer.from(text)});

async function check(page,url){
  const errors=[];let expected=[];
  page.on("pageerror",e=>errors.push(e.message));
  page.on("console",m=>{if(m.type()==="error"&&!/Failed to load resource/.test(m.text()))errors.push(m.text());});
  page.on("response",r=>{if(r.status()>=400&&!expected.includes(r.status()))errors.push(r.status()+" "+new URL(r.url()).pathname);});
  page.on("dialog",d=>d.accept());
  page.setDefaultTimeout(20000);
  const post=(path,body)=>page.evaluate(([p,b])=>fetch(p,{method:"POST",headers:{"X-Laserbox-Session":session.session},body:b})
    .then(r=>r.json()),[path,body]);
  const scene=name=>post("/api/shop/fixture/scene",JSON.stringify({scene:name}));
  const uploads=async()=>(await post("/api/shop/fixture/uploads","{}")).uploads;
  const drive=name=>post("/api/live/jobs?name="+encodeURIComponent(name),"");
  const shot=async name=>{if(process.env.SHOTS)await page.screenshot({path:resolve(process.env.SHOTS,name+".png"),fullPage:true});};
  const stage=text=>{assert.deepEqual(errors,[]);console.log("Passed",text);};
  const tab=async(id,title)=>{await page.locator("#shop-tabs button",{hasText:title}).click();await page.locator("#shop-"+id).waitFor();return page.locator("#shop-"+id);};
  const step=(box,n)=>box.locator("section").nth(n-1);
  const press=(box,name)=>box.getByRole("button",{name,exact:true}).click();
  const has=(where,text)=>where.getByText(text).first().waitFor();
  /* Painted overlay pixels: the pink cut line. */
  const pink=where=>where.locator("canvas").evaluate(c=>{const d=c.getContext("2d").getImageData(0,0,c.width,c.height).data;
    let n=0;for(let i=0;i<d.length;i+=4)if(d[i]>180&&d[i+1]<60&&d[i+2]>70&&d[i+2]<150)n++;return n;});

  await page.goto(url);
  await page.locator('button[data-view="shop"]').click();
  let box=await tab("align","Camera matching");
  await has(box,"The camera is not matched to the beam");
  assert.ok(await step(box,2).getByText("Finish step 1 first.").isVisible());
  assert.ok(!await step(box,5).getByRole("button",{name:"Save this matching"}).isVisible());
  await shot("align-1-empty");

  // Bad input is explained beside the button, and the whole first step works from the keyboard.
  expected=[400];
  await step(box,1).getByLabel("Width, mm").fill("50");
  await press(box,"Show where it goes");
  await has(step(box,1),"Enter a sheet width from 100 to 490.");
  expected=[];
  await step(box,1).getByLabel("Width, mm").fill("300");
  await step(box,1).getByRole("button",{name:"Show where it goes"}).focus();
  await page.keyboard.press("Enter");
  await has(step(box,2),"top left corner at X 95, Y 45 mm");
  await page.waitForFunction(()=>document.activeElement?.id==="shop-align-step-2");
  await page.waitForTimeout(400);
  assert.ok(await pink(step(box,2))>2500,"The planned crosses are not drawn");
  await shot("align-2-place");
  await press(box,"Send the marks to the laser");
  await has(step(box,3),"Ready. Press the button on the Laserbox.");
  await has(step(box,4),"Wait until the laser has finished.");
  await shot("align-3-waiting");
  await drive("to:running");
  await has(step(box,3),"Running. Stay with the machine.");
  await post("/api/live/action",JSON.stringify({action:"stop"}));
  await has(step(box,3),"start again at step 1");
  stage("sheet, planned crosses, upload that waits for the button, live progress");

  await scene("few-marks");
  await press(box,"Take the photo and find the marks");
  await has(step(box,5),"This photo cannot be used.");
  await has(step(box,5),"No mark was found there.");
  assert.ok(!await step(box,5).getByRole("button",{name:"Save this matching"}).isVisible());
  await shot("align-4-refused");
  await scene("marks");
  await press(box,"Take another photo");
  await page.keyboard.press("Enter");
  await has(step(box,5),"Good. The camera can be corrected");
  await has(step(box,5),"20 of 20");
  await shot("align-5-result");
  await has(box,"The camera is not matched to the beam");
  await press(box,"Save this matching");
  await has(box,"Matched to the beam with 20 marks");
  await shot("align-6-saved");
  stage("refused photo with reasons, good photo, saved only after the click");
  await page.reload();
  await page.locator('button[data-view="shop"]').click();
  box=await tab("align","Camera matching");
  await has(box,"Matched to the beam with 20 marks");
  await has(step(box,2),"top left corner at X 95, Y 45 mm");
  stage("plan and matching survive a reload");

  box=await tab("printcut","Print and cut");
  await has(box,"Matched to the beam");
  await shot("printcut-1-empty");
  await box.getByLabel("Design file (SVG)").setInputFiles(svg("broken.svg","no svg"));
  expected=[400];
  await has(step(box,1),"This file is not a readable SVG.");
  assert.ok(await box.getByRole("button",{name:"Make the sheet"}).isDisabled());
  expected=[];
  await box.getByLabel("Design file (SVG)").setInputFiles(svg("label.svg",LABEL));
  await has(step(box,1),"Which lines should the laser follow?");
  assert.ok(await box.getByLabel("#ff0000").isChecked());
  await box.getByLabel("#ff0000").uncheck();
  assert.ok(await box.getByRole("button",{name:"Make the sheet"}).isDisabled());
  await box.getByLabel("#ff0000").check();
  await press(box,"Make the sheet");
  await has(step(box,2),"Print at 100 %.");
  const [saved]=await Promise.all([page.waitForEvent("download"),press(box,"Save the file to print")]);
  assert.equal(saved.suggestedFilename(),"Print - label.svg");
  await shot("printcut-2-sheet");
  await scene("covered-sheet");
  await step(box,3).getByLabel("Height of the printed surface").fill("3");
  await press(box,"Take the photo and find the marks");
  await has(step(box,4),"Only 2 of 4 marks can be seen.");
  assert.ok(!await box.getByRole("button",{name:"Yes, cut here"}).isVisible());
  await shot("printcut-3-refused");
  await scene("sheet");
  await press(box,"Take another photo");
  await page.keyboard.press("Enter");
  await has(step(box,4),"Found 4 of 4 marks.");
  assert.ok(await pink(step(box,4))>2000,"The cut line is not drawn");
  assert.equal((await uploads()).length,0);
  await shot("printcut-4-found");
  await press(box,"Yes, cut here");
  await press(box,"Put it in LightBurn");
  await has(step(box,5),"Imported in the right place.");
  assert.ok(await box.getByRole("button",{name:"Put it in LightBurn"}).isDisabled());
  const [first]=await uploads();
  assert.equal(first.origin,"center");
  assert.ok(first.position_x>200&&first.position_x<280);
  expected=[400];
  await press(box,"Check the waiting job");
  await has(step(box,5),"No job is waiting on the Laserbox.");
  expected=[];
  await drive("Label");
  await press(box,"Check the waiting job");
  await has(step(box,5),"The job is in the right place");
  await shot("printcut-5-checked");
  await post("/api/live/action",JSON.stringify({action:"stop"}));
  stage("printed sheet, refused photo, cut line, one import at its position, job check");

  box=await tab("blanks","Loose blanks");
  await box.getByLabel("Design file (SVG)").setInputFiles(svg("tag.svg",TAG));
  await has(step(box,1),"Read tag.svg, 18 x 8 mm.");
  await scene("empty");
  await press(box,"Take the photo and find the blanks");
  await has(step(box,3),"Add clear or dark blanks by hand.");
  await has(step(box,4),"Tick at least one blank");
  await shot("blanks-1-empty");
  await scene("blanks");
  await press(box,"Take the photo and find the blanks");
  await has(step(box,4),"The design is placed on 3 blanks.");
  const piece=step(box,3).locator("li").filter({has:page.locator("strong",{hasText:"Piece"})});
  assert.equal(await piece.count(),1);
  await shot("blanks-2-found");
  await piece.getByRole("button",{name:/Remove/}).click();
  await piece.waitFor({state:"detached"});
  await box.getByLabel("Blank 1",{exact:true}).focus();
  await page.keyboard.press("Space");
  await has(step(box,4),"The design is placed on 2 blanks.");
  assert.equal(await page.evaluate(()=>document.activeElement.dataset.key),"use1","Keyboard focus was lost");
  await step(box,3).locator("summary").click();
  await step(box,3).locator("canvas").click({position:{x:400,y:300}});
  assert.ok(await box.getByLabel("Middle X, mm").inputValue()>100);
  await box.getByLabel("Middle X, mm").fill("400");
  await box.getByLabel("Middle Y, mm").fill("200");
  await press(box,"Add this blank");
  await has(step(box,4),"The design is placed on 3 blanks.");
  await box.getByLabel("Free margin around the design, mm").fill("40");
  await has(step(box,4),"does not fit on blank");
  assert.ok(await box.getByRole("button",{name:"Yes, this is right"}).isDisabled());
  await box.getByLabel("Free margin around the design, mm").fill("2");
  await has(step(box,4),"The design is placed on 3 blanks.");
  await box.getByRole("button",{name:/Turn the design/}).first().click();
  await has(step(box,4),"The design is placed on 3 blanks.");
  await page.waitForTimeout(600);
  await press(box,"Yes, this is right");
  await press(box,"Put it in LightBurn");
  await has(step(box,5),"Imported in the right place.");
  const all=await uploads();
  assert.equal(all.length,2);
  assert.equal(all[1].svg.split("<path").length-1,3);
  await shot("blanks-3-sent");
  await box.getByLabel("Blank 1",{exact:true}).check();
  await has(step(box,5),"Confirm the placement first.");
  stage("empty bed, corrections, keyboard, margin, one confirmed import, change needs a new confirmation");

  for(const [id,title] of [["align","Camera matching"],["printcut","Print and cut"],["blanks","Loose blanks"]]){
    await page.setViewportSize({width:390,height:844});
    await tab(id,title);
    const over=await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
    assert.ok(over<=1,id+" overflows phone width by "+over+" px");
    const unnamed=await page.evaluate(name=>[...document.querySelectorAll("#shop-"+name+" :is(button,input,select)")]
      .filter(n=>!(n.textContent.trim()&&n.tagName==="BUTTON"||n.getAttribute("aria-label")||n.labels?.length)).length,id);
    assert.equal(unnamed,0,id+" has controls without a name");
    await shot(id+"-phone");
  }
  stage("phone width and named controls");
}

(async()=>{
  const fixture=spawn(process.env.PYTHON||"python3",["-B","tests/shop_fixture.py","--port","0"],
    {cwd:root,env:{...process.env,PYTHONPATH:root},stdio:["ignore","pipe","inherit"]});
  let browser;
  try{
    const [address]=await once(createInterface({input:fixture.stdout}),"line",{signal:AbortSignal.timeout(15000)});
    assert.match(address,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser=await chromium.launch({headless:true,args:["--disable-background-networking"]});
    const page=await browser.newPage({viewport:{width:1366,height:900},serviceWorkers:"block"});
    await page.route("**/*",route=>new URL(route.request().url()).origin===address?route.continue():route.abort());
    try{await check(page,address);}
    catch(e){if(process.env.SHOTS)await page.screenshot({path:resolve(process.env.SHOTS,"failed.png"),fullPage:true});throw e;}
  }finally{
    await browser?.close();
    fixture.kill();
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
