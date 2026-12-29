#!/usr/bin/env node
/* Trace, offcut shelf, quotes and tube care in a real browser against shop_tools_fixture.py.
   Run like check_dashboard.js. SHOTS=folder saves pictures of the pages. */
"use strict";

const assert=require("node:assert/strict");
const {spawn}=require("node:child_process");
const {once}=require("node:events");
const {readFileSync}=require("node:fs");
const {resolve}=require("node:path");
const {createInterface}=require("node:readline");
const {chromium}=require("playwright");
const root=resolve(__dirname,"..");

async function check(page,url,support){
  const errors=[],asked=[];
  let expected=[],answer=true;
  page.on("pageerror",e=>errors.push(e.message));
  page.on("console",m=>{if(m.type()==="error"&&!/status of (4|5)/.test(m.text()))errors.push(m.text());});
  page.on("response",r=>{if(r.status()>=400&&!expected.includes(r.status()))errors.push(r.status()+" "+new URL(r.url()).pathname);});
  page.on("dialog",d=>{asked.push(d.message());if(!answer)return d.dismiss();return d.accept(d.type()==="prompt"?"Rack B":undefined);});
  await page.context().route("**/*",route=>{
    if(new URL(route.request().url()).origin===url)return route.continue();
    errors.push("The page asked another origin");return route.abort();
  });
  page.setDefaultTimeout(12000);
  const stage=text=>{assert.deepEqual(errors,[]);console.log("Passed",text);};
  const shot=async name=>{if(process.env.SHOTS)await page.screenshot({path:process.env.SHOTS+"/"+name+".png",fullPage:true});};
  const tool=async(id,name)=>{await page.locator("#shop-tabs button",{hasText:name}).click();await page.locator("#shop-"+id).waitFor();return page.locator("#shop-"+id);};
  const button=(area,name)=>area.getByRole("button",{name,exact:true});
  const says=(area,text)=>area.getByText(text).first().waitFor();
  const drive=name=>page.evaluate(async name=>{
    const {session}=await (await fetch("/api/session")).json();
    await fetch("/api/live/jobs?name="+encodeURIComponent(name+".nc"),{method:"POST",headers:{"X-Laserbox-Session":session},body:""});
  },name);
  const named=async id=>assert.deepEqual(await page.evaluate(id=>[...document.querySelectorAll("#shop-"+id+" button,#shop-"+id+" input,#shop-"+id+" select,#shop-"+id+" textarea")]
    .filter(n=>!(n.textContent.trim()||n.getAttribute("aria-label")||n.labels?.length)).map(n=>n.outerHTML),id),[],"Unnamed controls on "+id);
  /* A click on the photo, in bed mm. */
  const point=async(canvas,x,y)=>{const b=await canvas.boundingBox();await canvas.click({position:{x:x/490*b.width,y:y/290*b.height}});};

  await page.goto(url);
  await page.locator('button[data-view="shop"]').click();

  // ------------------------------------------------------------------ tracing
  let area=await tool("trace","Trace a drawing");
  await says(area,"The camera is not matched to the beam");
  assert.ok(await button(area,"Find the lines").isHidden());
  await area.getByLabel(/^Height of the paper/).fill("3");         // the fixture's camera is exact at 3 mm
  await button(area,"Take the photo").focus();
  await page.keyboard.press("Enter");
  await says(area,"Click one corner of the drawing");
  assert.ok(await button(area,"Find the lines").isDisabled());
  // The edges can be typed, so no mouse is needed.
  for(const [name,value] of [["Left",45],["Top",45],["Right",175],["Bottom",135]])await area.getByLabel(name,{exact:true}).fill(String(value));
  await says(area,"Chosen: 130 x 90 mm");
  await button(area,"Find the lines").click();
  await says(area,"2 lines found, 100");
  await shot("trace");
  assert.ok(await button(area,"Put it in LightBurn").isHidden(),"Export before confirming");
  const canvas=area.getByRole("img",{name:/Photo of the bed/});
  await point(canvas,80,65);await says(area,"Now click the opposite corner");
  assert.ok(await button(area,"These lines are right").isHidden(),"A new area must hide the old result");
  await point(canvas,130,115);
  await button(area,"Find the lines").click();
  await says(area,/^1 line found, 2[89]\.\d+ x 2[89]\./);
  await button(area,"These lines are right").click();
  await button(area,"Put it in LightBurn").click();
  await says(area,"Sent to LightBurn");
  const [sent]=JSON.parse(readFileSync(support+"/imports.json","utf8"));
  assert.equal(sent.origin,"center");
  assert.ok(Math.abs(sent.position_x-105)<.6&&Math.abs(sent.position_y-90)<.6,JSON.stringify([sent.position_x,sent.position_y]));
  assert.ok(await button(area,"Put it in LightBurn").isDisabled());
  const [file]=await Promise.all([page.waitForEvent("download"),button(area,"Save the file instead").click()]);
  assert.match(file.suggestedFilename(),/^trace-.*\.svg$/);
  await named("trace");
  stage("trace: keyboard area, mouse area, confirmation before LightBurn, exact position, file");

  // ------------------------------------------------------------------ offcuts
  area=await tool("offcuts","Offcut shelf");
  await says(area,"The shelf is empty");
  await button(area,"Add a piece").click();
  await button(area,"Take the photo").click();
  await button(area,"Find the edges for me").click();
  await says(area,"More than one sheet was found");
  await area.getByLabel(/Sheet \d, 200\S* x 1(60|59|61)\S* mm/).check();
  await shot("offcuts-outline");
  await button(area,"This outline is right").click();
  expected=[];
  await button(area,"Save this piece").click();
  await says(area,"Material must have 1 to 60 characters");
  await area.getByLabel(/^Material, for example/).fill("White acrylic");
  await button(area,"Save this piece").click();
  await says(area,"Saved as piece 1");
  const five=area.locator("#offcuts-add-step-5").locator("xpath=..");
  await five.getByLabel("Width, mm").fill("80");await five.getByLabel("Height, mm").fill("60");
  await button(five,"Find a place on this piece").click();
  await says(five,"Centre at");
  stage("offcuts: detection, choosing a sheet, saving, place on the bed");

  await button(area,"Take the photo").click();
  await button(area,"Mark the corners myself").click();
  for(const [x,y] of [[260,50],[340,50],[340,190],[260,190]]){
    await area.getByLabel("X",{exact:true}).fill(String(x));await area.getByLabel("Y",{exact:true}).fill(String(y));
    await button(area,"Add this corner").press("Enter");
  }
  await says(area,"Outline: 4 corners");
  await button(area,"Use this outline").click();
  await says(area,"80 x 140 mm. Compare this with a ruler");
  await button(area,"This outline is right").click();
  await button(area,"Save this piece").click();
  await says(area,"Saved as piece 2");
  await button(area,"Find room for a design").click();
  const fit=area.locator("#offcuts-fit");
  await fit.getByLabel("Width, mm").fill("60");await fit.getByLabel("Height, mm").fill("50");
  await button(fit,"Look on the shelf").click();
  await says(fit,"2 pieces have room");
  await shot("offcuts-fit");
  assert.match(await fit.locator(".sk-rows>li").first().innerText(),/Piece 2/,"The smallest piece comes first");
  await button(fit.locator(".sk-rows>li").first(),"I have cut it. Take this area off").click();
  await says(fit,"Usable before 112 cm², after 82 cm²");
  await button(fit,"Yes, save the smaller piece").click();
  await says(fit,"now has 82 cm² usable");
  await fit.getByLabel("A design file (SVG)").check();
  await fit.getByLabel("Design file (SVG)",{exact:true}).setInputFiles({name:"ring.svg",mimeType:"image/svg+xml",buffer:Buffer.from(
    '<svg xmlns="http://www.w3.org/2000/svg" width="150mm" height="40mm" viewBox="0 0 150 40"><rect x="1" y="1" width="148" height="38" fill="none" stroke="#ff0000"/></svg>')});
  await says(fit,"Read ring.svg");
  await button(fit,"Look on the shelf").click();
  await says(fit,"1 piece has room");
  await fit.getByLabel("The drawing on the Toolpath page").check();
  expected=[400];
  await button(fit,"Look on the shelf").click();
  await says(fit,"There is no complete drawing on the Toolpath page");
  expected=[];
  await button(area,"My pieces").click();
  await page.getByRole("button",{name:"Change the note, piece 1"}).click();
  await says(area,"Rack B");
  await page.getByRole("button",{name:"Remove, piece 2"}).click();
  await says(area,"You can still find it under Removed");
  await area.getByLabel("Show").selectOption("deleted");
  answer=false;
  await page.getByRole("button",{name:"Erase for good, piece 2"}).click();
  assert.match(asked.at(-1),/cannot be undone/);
  assert.equal(await area.locator("#offcuts-list .sk-rows>li").count(),1,"Cancel keeps the piece");
  answer=true;
  await page.getByRole("button",{name:"Erase for good, piece 2"}).click();
  await says(area,"Piece 2 was erased");
  await area.getByLabel("Show").selectOption("shelf");
  await shot("offcuts-list");
  await named("offcuts");
  stage("offcuts: corners from the keyboard, search, used area, SVG, notes, remove and erase");

  // ------------------------------------------------------------------- quotes
  area=await tool("quote","Quotes");
  await says(area,"No quotes yet");
  await says(area,"Fill in your rates. No price can be worked out until you do");
  await shot("quote-empty");
  await button(area,"New quote").click();
  const edit=area.locator("#quote-edit"),rates=area.locator("#quote-rates");
  await says(edit,"Fill in your rates");await says(edit,"No price yet");
  await edit.getByLabel("What is it?").fill("Door sign");
  await edit.getByLabel("How many pieces").fill("10");
  await edit.getByLabel("Minutes for one run").fill("10");
  await edit.getByLabel("Pieces made in one run").fill("5");
  await edit.getByLabel(/^No charge/).check();
  await edit.getByLabel("Minutes once for the whole order").fill("30");
  await edit.getByLabel("Minutes for every piece").fill("0");
  assert.ok(!/\d\.\d\d USD/.test(await edit.innerText()),"No amounts without rates");
  await button(edit,"Fill in my rates").click();
  for(const [name,value] of [["Shop name (printed on the quote)","Test Shop"],["One hour of laser time","60"],["One hour of your own time","40"],["Setup fee for each order","5"],
    ["Smallest amount you charge","0"],["Percent",null]])if(value!==null)await rates.getByLabel(name,{exact:true}).fill(value);
  await rates.locator("#quote-rates-step-3").locator("xpath=..").getByLabel("Percent",{exact:true}).fill("50");
  await rates.getByLabel("I charge this tax:").check();
  await rates.getByLabel("Tax 1, name").fill("HST");
  await rates.locator("#quote-rates-step-4").locator("xpath=..").getByLabel("Percent",{exact:true}).first().fill("13");
  await button(rates,"Add a material").click();
  await rates.getByLabel("Name",{exact:true}).fill("Birch");
  await shot("quote-rates");
  await button(rates,"Save my rates").click();
  await says(rates,"Saved. New prices use these rates");
  await button(area.locator(".switches").first(),"Quote").click();
  // 20 min at 60 = 20.00, 30 min at 40 = 20.00, half as much again = 60.00, setup 5.00, 13 % tax.
  await says(edit,"Total 73.45 USD with tax");
  await says(edit,"65.00 USD");
  assert.ok(await button(edit,"Save the customer's page").isHidden());
  await button(edit,"Save the quote").click();
  await says(edit,"Saved as Q");
  await shot("quote-edit");
  const [customer]=await Promise.all([page.waitForEvent("download"),button(edit,"Save the customer's page").click()]);
  assert.match(readFileSync(await customer.path(),"utf8"),/Test Shop[\s\S]*\$73\.45/);
  await button(edit,"Show finished jobs").click();
  await edit.getByLabel("Finished job").waitFor();
  await says(edit,"This time is an estimate");
  await button(edit,"Use its measured time").click();
  await says(edit,"The price before tax was 65.00 and is now");
  await says(edit,"Measured on the finished job “Name plate”");
  await edit.getByLabel("How many pieces").fill("20");
  await says(edit,"with changes that are not saved yet");
  await button(edit,"Save the quote").click();
  await says(edit,/^Quote Q\S+, saved$/);
  await says(edit,"Measured on the finished job “Name plate”");
  await edit.getByLabel("Minutes for one run").fill("4");
  assert.ok(!/Measured on/.test(await edit.innerText()),"A typed time is not a measured one");
  answer=false;
  await button(edit,"Start a new quote").click();
  assert.match(asked.at(-1),/not saved/);
  assert.equal(await edit.getByLabel("What is it?").inputValue(),"Door sign");
  answer=true;
  await edit.locator("summary",{hasText:"Read it from a LightBurn file"}).click();
  await edit.getByLabel("G-code file").setInputFiles({name:"a.nc",mimeType:"text/plain",buffer:Buffer.from("G21 G90 G94\nM4\nG0 X40 Y30\nG1 X100 S600 F1020\nY70\nX40\nY30\nM5\nM2\n")});
  await button(edit,"Read the time").click();
  await says(edit,"This is an estimate. Nothing was sent to the laser");
  await button(area,"My quotes").click();
  await says(area,"USD with tax");
  await named("quote");
  stage("quotes: empty rates, price from the server, customer page, measured time only from a picked job");

  // ---------------------------------------------------------------- tube care
  area=await tool("tubecare","Tube care");
  await says(area,"No warning from the checks that could run");
  await says(area,"They do not show that water is flowing");
  await says(area,"Condensation. Type in the room temperature and humidity");
  assert.ok(!/\bsafe\b|\bOK\b|all good/i.test(await area.innerText()));
  await area.getByLabel("Room temperature, °C").fill("30");await area.getByLabel("Room humidity, %").fill("90");
  await button(area,"Save the room reading").click();
  await says(area,"Set how long a room reading counts");
  await area.getByLabel("Room reading counts for, min").fill("60");
  await button(area,"Save the limits").click();
  await says(area,"Warning: Water could condense on the laser tube");
  await page.locator("#shop-tabs button",{hasText:"Tube care: warning"}).waitFor();
  await shot("tubecare");
  await area.getByLabel(/^What to do, for example/).fill("Change the water");
  await area.getByLabel("Every how many job hours").fill("50");
  await button(area,"Add a reminder").click();
  await says(area,"Mark it done once to start counting");
  await page.getByRole("button",{name:"Change the water, done now"}).click();
  await says(area,"50 job hours left");
  await drive("hours:151");await drive("water:46");
  await area.getByLabel("Room humidity, %").fill("20");
  await button(area,"Save the room reading").click();
  await says(area,"Urgent. The water is 46.0 °C");
  await says(area,"Due now. 51 job hours");
  await page.locator("#toast").filter({hasText:"Tube care. The water is 46.0"}).waitFor();
  await named("tubecare");
  stage("tube care: quiet wording, what was not checked, room air, limits, service, urgent notice");

  await page.setViewportSize({width:390,height:844});
  for(const [id,name] of [["trace","Trace a drawing"],["offcuts","Offcut shelf"],["quote","Quotes"],["tubecare","Tube care"]]){
    area=await tool(id,name);
    for(const tab of await area.locator(".switches button").all()){
      await tab.click();
      const over=await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
      assert.ok(over<=1,id+" overflows phone width by "+over+" px");
    }
    const over=await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
    assert.ok(over<=1,id+" overflows phone width by "+over+" px");
    await shot("phone-"+id);
  }
  stage("phone width");
}

(async()=>{
  const fixture=spawn(process.env.PYTHON||"python3",["-B","tests/shop_tools_fixture.py"],{cwd:root,env:{...process.env,PYTHONPATH:root},stdio:["ignore","pipe","inherit"]});
  const closed=once(fixture,"close");
  let browser;
  try{
    const [line]=await Promise.race([once(createInterface({input:fixture.stdout}),"line",{signal:AbortSignal.timeout(15000)}),
      closed.then(()=>{throw Error("The fixture ended before startup");})]);
    const [url,support]=line.split(" ");
    assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser=await chromium.launch({headless:true,args:["--disable-background-networking","--disable-component-update"]});
    const page=await browser.newPage({viewport:{width:1366,height:900},serviceWorkers:"block"});
    try{await check(page,url,support);}
    catch(e){if(process.env.SHOTS)await page.screenshot({path:process.env.SHOTS+"/failed.png",fullPage:true});throw e;}
  }finally{
    await browser?.close();
    fixture.kill("SIGINT");
    await closed;
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
