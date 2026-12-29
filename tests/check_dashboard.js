#!/usr/bin/env node
/* Headless integration checks against our own disposable loopback fixture. */
"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {resolve} = require("node:path");
const {createInterface} = require("node:readline");
const {setTimeout:delay} = require("node:timers/promises");
const {chromium} = require("playwright");

const root = resolve(__dirname, "..");
const vector = "G21G90\nG0X40Y30\nM4G1X100F1020S600\nY70\nX40\nY30\nM5M2\n";
const scan = "G90G21\nG0X9Y10\nM4S0F600\nG1X10\nX11S250\nX12S0\nX13S500\nX14S1000\n" +
             "X15S0\nY11\nX14\nX13S1000\nX12S500\nX11S0\nX10S250\nX9S0\nM5M2\n";

async function check(page, url) {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", r => {
    if (r.status() >= 400) errors.push(r.status()+" "+new URL(r.url()).pathname);
  });
  await page.context().route("**/*", route => {
    const request = new URL(route.request().url());
    const unsupported = /^\/api\/(pair|design|quit)(\/|$)/;
    if (request.origin !== url || unsupported.test(request.pathname)) {
      errors.push("Unexpected request outside the test scope");
      return route.abort();
    }
    return route.continue();
  });
  page.setDefaultTimeout(6500);
  const byId = id => page.locator("#"+id);
  const click = id => byId(id).click();
  const text = (id, expected) => byId(id).filter({hasText:expected}).waitFor();
  const tab = async id => {
    await page.locator('button[data-view="'+id+'"]').click();
    await byId(id).waitFor();
  };
  const expand = id => byId(id).locator(":scope > summary").click();
  const upload = (name, data) => byId("gcode").setInputFiles({
    name, mimeType:"text/plain", buffer:Buffer.from(data)
  });
  const stage = message => {
    assert.deepEqual(errors, []);
    console.log("Passed", message);
  };

  try {
    await page.goto(url);
    await text("state", "Idle");
    await text("camera-state", "2592 × 1944");
    await text("project", "6 shapes · Unsaved");
    await text("layers", "17 mm/s · 60%");
    await tab("setup");
    await click("more-lb");
    await text("lb-detail", "Layer slots");
    stage("raw camera and simulated editor snapshot");

    await tab("job");
    await click("demo");
    await text("job-source", "Example");
    await text("metrics", "S900");
    await upload("rectangle.gcode", vector);
    await text("job-source", "G-code file");
    await text("dimensions", "60 × 40 mm");
    await text("metrics", "S600");
    await click("process-check");
    await text("process-report", "Same numeric requests");
    await text("process-report", "17 mm/s · 60%");
    stage("example, file import and process review");

    await expand("exposure-panel");
    await click("heat-toggle");
    await text("heat-result", "Peak cell");
    const heatPixels = () => byId("heat").evaluate(c => {
      const rgba=c.getContext("2d").getImageData(0,0,c.width,c.height).data;
      let count=0;
      for(let i=3;i<rgba.length;i+=4) if(rgba[i]) count++;
      return count;
    });
    const original = await heatPixels();
    assert.ok(original>0, "Map has no coloured cells");
    await byId("zoom-art").check();
    assert.ok(await heatPixels()>original*3, "Fit design did not zoom the map");
    await click("heat-toggle");
    assert.equal(await heatPixels(),0);
    await byId("zoom-art").uncheck();
    stage("requested exposure pixels, zoom and hide");

    for (const button of ["play-frame", "play-hull"]) {
      await click(button);
      await text("play-state", "Playing");
      await click("play-pause");
      await text("play-state", "Paused");
      await text("play-pos", "S0 requested");
      if (button==="play-hull") await text("frame-stats", "4 vertices");
      await click("play-pause");
      await text("play-state", "Playing");
      await click("play-cancel");
      await text("play-state", "Cancelled");
    }
    stage("rectangular and rubber-band frame, pause, resume and cancel");

    await expand("stock-review");
    const observed = {width_mm:60, height_mm:40, center_x_mm:245, center_y_mm:145,
                      passes:1, speed_mm_s:17, power_percent:60};
    for (const [key, value] of Object.entries(observed)) await byId("stock-"+key).fill(String(value));
    await byId("stock-operation").selectOption("cut");
    await click("stock-check");
    await text("stock-result", "Readings within display tolerances");
    await byId("stock-width_mm").fill("65");
    assert.ok(await byId("stock-result").isHidden());
    await click("stock-check");
    await text("stock-result", "Size differs");
    stage("matching and mismatched stock editor readings");

    await tab("motion");
    await click("layer-rate");
    assert.equal(await byId("speed").inputValue(),"17");
    await expand("sweep-box");
    await click("sweep");
    await text("sweep-report", "Lookahead");
    assert.equal(await page.locator("#sweep-report table tr").count(),5);
    await text("sweep-report", "150%");
    stage("layer speed and four motion model comparisons");

    await tab("job");
    await click("on-bed");
    await text("camera-state", "1960 × 1160");
    await expand("offcuts");
    await click("outline");
    await text("camera-state","Frozen");
    const {width,height} = await byId("frame").boundingBox();
    const point = (x,y) => byId("frame").click({position:{x:x*width, y:y*height}});
    for (const [x,y] of [[.12,.12],[.88,.12],[.88,.88],[.12,.88]]) await point(x,y);
    await text("offcut-result","4 vertices");
    await click("keepout");
    await point(.45,.43);
    await point(.55,.57);
    await text("offcut-result","1 exclusion.");
    await point(.5,.5);
    await text("offcut-result","touches an exclusion");
    assert.ok(!await byId("overlay").isChecked());
    await click("fit-cut");
    await text("offcut-result","Preview centre");
    assert.ok(await byId("overlay").isChecked());
    await click("freeze");
    await text("camera-state","1960 × 1160");
    assert.ok(!await byId("overlay").isChecked());
    assert.ok(await byId("fit-cut").isDisabled());
    await text("offcut-result","chosen margin in this preview");
    stage("corrected outline, keepout rejection, placement and abandonment");

    // Generate two distinct check sheets in memory. One check point moves by
    // a single raw pixel, equivalent to 0.25 mm on the fixture's affine grid.
    const sheets=await page.evaluate(async()=>{
      const {id:grid_id}=await (await fetch("/api/grid")).json();
      const {session}=await (await fetch("/api/session")).json();
      const points=[[400,400],[1120,400],[1120,880],[400,880],[544,544],[940,568],[724,784]];
      const results=[];
      for (const offset of [0,1]) {
        points[4][0]=544+offset;
        const response=await fetch("/api/sheet",{method:"POST",headers:{"X-Laserbox-Session":session},
          body:JSON.stringify({grid_id,points,width:180,height:120,tolerance:1})});
        results.push((await response.json()).record);
      }
      return results;
    });
    await expand("sheet-review");
    await byId("sheet-files").setInputFiles(sheets.map((data,index)=>({
      name:"synthetic-"+index+".json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify(data))
    })));
    for(const input of await page.locator("#sheet-list input").all()) await input.fill("3");
    await click("compare-sheets");
    await text("sheet-results","2 distinct observations · 6 independent check points");
    await text("sheet-results","0.25 mm");
    stage("synthetic sheet comparison");

    await tab("quality");
    for (const [mode, count, value] of [["scan-mode",6,"0.03 mm signed offset"],["shape-mode",3,"Full kerf"]]) {
      await click(mode);
      await click("measure-example");
      await click("measure-submit");
      await text("measure-report","Sample · "+count+" readings");
      await text("measure-report",value);
      await click("measure-clear");
      assert.equal(await byId("measure-input").inputValue(),"");
      assert.ok(await byId("measure-report").isHidden());
    }
    stage("scan offset and kerf sample tables");

    await tab("job");
    await upload("serpentine.nc",scan);
    await text("scan-review","2 rows on X");
    await expand("raster-panel");
    await click("raster-generate");
    await text("proof-note","6 × 2 samples");
    await byId("proof-canvas").waitFor();
    const rows=await byId("proof-canvas").evaluate(canvas => {
      const c=canvas.getContext("2d");
      return [164,316].map(y=>Array.from({length:6},(_,i)=>c.getImageData(90+156*i,y,1,1).data[0]));
    });
    assert.deepEqual(rows,Array(2).fill([255,191,255,128,0,255]));
    stage("serpentine grayscale proof with internal blank intervals");

    await tab("setup");
    await text("connection-description", "Laserbox LIVE");
    stage("setup panel");

    await page.setViewportSize({width:390,height:844});
    for (const id of ["camera","motion","quality","setup","job"]) {
      await tab(id);
      const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
      assert.ok(overflow<=1, id+" view overflows mobile width by "+overflow+" px");
    }
    await click("clear");
    await text("job-source","Load a G-code file");
    assert.ok(await byId("raster-panel").isHidden());
    assert.ok(await byId("play-frame").isDisabled());
    stage("mobile tab widths and clearing stale analysis");
  } catch (error) {
    if (errors.length) console.error(errors);
    throw error;
  }
}

/* The Live page against the pretend driver of dashboard_fixture.py --live. */
async function checkLive(page, url) {
  const errors=[], asked=[];
  let expected=[];
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", r => {
    if (r.status()>=400 && !expected.includes(r.status())) errors.push(r.status()+" "+new URL(r.url()).pathname);
  });
  page.on("dialog", dialog => {asked.push(dialog.message());dialog.accept();});
  await page.context().route("**/*", route => {
    if (new URL(route.request().url()).origin===url) return route.continue();
    errors.push("The page asked another origin");
    return route.abort();
  });
  page.setDefaultTimeout(6500);
  const byId=id=>page.locator("#"+id);
  const text=(id,expect)=>byId(id).filter({hasText:expect}).waitFor();
  const visible=id=>byId(id).isVisible();
  const shot=name=>process.env.SHOTS&&page.screenshot({path:process.env.SHOTS+"/"+name+".png",fullPage:true});
  const post=(path,body)=>page.evaluate(async([path,body])=>{
    const {session}=await (await fetch("/api/session")).json();
    const r=await fetch(path,{method:"POST",headers:{"X-Laserbox-Session":session},body});
    return [r.status,await r.json()];
  },[path,body]);
  const drive=name=>post("/api/live/jobs?name="+encodeURIComponent(name+".nc"),"");
  const stage=message=>{assert.deepEqual(errors,[]);console.log("Passed",message);};
  // Magenta pixels are the job outline. The fixture's bed picture has none.
  const outline=()=>byId("lv-bed").evaluate(c=>{
    const p=c.getContext("2d").getImageData(0,0,c.width,c.height).data;let n=0,left=c.width,right=0;
    for(let i=0;i<p.length;i+=4)if(p[i]>180&&p[i+1]<40&&p[i+2]>70&&p[i+2]<150){const x=i/4%c.width;n++;left=Math.min(left,x);right=Math.max(right,x);}
    return {n,left:left/4,right:right/4};
  });

  await page.goto(url);
  await text("lv-phase","Ready for a job");
  assert.equal(await page.evaluate(()=>document.body.dataset.mode),"live","A running driver opens on Live");
  assert.match(await page.title(),/^LIVE/);
  await text("mode-name","REAL LASER");
  const liveLook=await page.evaluate(()=>[getComputedStyle(document.querySelector("#mode")).backgroundColor,getComputedStyle(document.body).backgroundColor]);
  await page.locator('button[data-view="camera"]').click();
  await text("mode-name","PREVIEW");
  const previewLook=await page.evaluate(()=>[getComputedStyle(document.querySelector("#mode")).backgroundColor,getComputedStyle(document.body).backgroundColor]);
  assert.notDeepEqual(liveLook,previewLook);
  assert.ok(!/^LIVE/.test(await page.title()));
  await page.locator('button[data-view="live"]').click();
  assert.ok(await byId("lv-stop").isDisabled());
  assert.ok(await byId("lv-pause").isDisabled());
  await text("lv-bed-note","Live camera");
  await text("lv-sensors","21.4 °C");
  await text("lv-sensors","Not reported");
  await shot("live-idle");
  stage("live page, distinct live and preview modes, sensors and bed camera");

  const locked=async()=>await byId("lv-home").isDisabled()&&await byId("lv-measure").isDisabled()&&await page.locator('[data-jog="1,0"]').isDisabled();
  assert.ok(await locked(),"Moving needs permission first");
  await byId("lv-allow").click();
  assert.match(asked.at(-1),/Is the lid closed and the bed clear\?/);
  await byId("lv-end").waitFor();
  assert.ok(!await locked());
  await byId("lv-home").click();
  await text("lv-head","moving");
  assert.ok(await byId("lv-stop").isEnabled(),"Stop must work while the head moves");
  await byId("lv-stop").click();
  await byId("lv-allow").waitFor();
  assert.ok(await locked()&&await byId("lv-stop").isDisabled());
  stage("moving the head only after the question, Stop while it moves");

  const file={name:"bracket.nc",mimeType:"text/plain",buffer:Buffer.from(vector)};
  expected=[409];
  await byId("lv-file").setInputFiles(file);
  await text("toast","Set the material thickness first");
  assert.match(asked.at(-1),/Nothing starts until you press the button/);
  expected=[];
  await byId("lv-preset").selectOption("Sample board|5");
  await text("lv-advice-table","61%");
  await text("lv-advice-table","9 mm/s");
  await text("lv-thickness","5 mm (from preset)");
  await byId("lv-file").setInputFiles(file);
  await text("lv-phase","Press the button on the Laserbox");
  await text("lv-bed-note","X 40 to 100, Y 30 to 70 mm");
  await text("lv-bed-note","before the upload");
  const drawn=await outline();
  assert.ok(drawn.n>500 && Math.abs(drawn.left-40)<1.5 && Math.abs(drawn.right-100)<1.5,"Outline is off "+JSON.stringify(drawn));
  await byId("lv-outline").uncheck();
  assert.equal((await outline()).n,0);
  await byId("lv-outline").check();
  assert.ok(!await visible("lv-start"),"No start control unless the driver offers it");
  await shot("live-waiting");
  stage("material preset, dropped file waiting for the button, outline over the bed photo");

  expected=[409];
  assert.equal((await post("/api/live/action",JSON.stringify({action:"start",job:"JOB2"})))[1].code,"not_armed");
  assert.equal((await post("/api/live/action",JSON.stringify({action:"resume"})))[1].code,"button_required");
  expected=[400,409];
  assert.equal((await post("/api/live/action",JSON.stringify({action:"retire"})))[0],400);
  expected=[];
  await drive("gate:on");
  await byId("lv-arm").waitFor();
  assert.ok(!await visible("lv-go"));
  await byId("lv-arm").click();
  assert.match(asked.at(-1),/stand at the Laserbox/);
  await byId("lv-go").waitFor();
  await shot("live-armed");
  await byId("lv-go").click();
  await text("lv-start-text","STARTING IN");
  assert.ok(!await visible("lv-go"));
  await byId("lv-disarm").click();
  await byId("lv-arm").waitFor();
  assert.ok(!await visible("lv-go"));
  await text("lv-phase","Press the button");
  stage("start control only while the driver allows it, countdown and withdrawal");

  await drive("to:running");
  await text("lv-phase","Running");
  await text("lv-facts","42%");
  await page.locator('button[data-view="job"]').click();
  await text("strip-text","REAL JOB");
  await text("strip-text","42%");
  await shot("preview-with-job");
  await byId("strip-open").click();
  await byId("lv-pause").click();
  await text("lv-phase","Paused");
  assert.equal(await page.getByRole("button",{name:/resume/i}).count(),0,"Resuming belongs to the button on the machine");
  await byId("lv-stop").focus();
  await page.keyboard.press("Enter");
  await text("lv-advice","Stopped");
  await page.locator("#lv-jobs li").filter({hasText:"bracket"}).filter({hasText:"Stopped"}).waitFor();
  stage("progress, warning strip in the preview, pause, and stop from the keyboard");

  await page.getByRole("button",{name:"Photos of Name plate"}).click();
  await page.locator("#lv-photos img").waitFor();
  assert.ok(await page.locator("#lv-photos img").evaluate(i=>i.decode().then(()=>i.naturalWidth))===1960);
  await text("lv-photos-list","After: no photo");
  await page.keyboard.press("Escape");
  await page.getByRole("button",{name:"Send Name plate again"}).click();
  assert.match(asked.at(-1),/WAITS/);
  await text("lv-phase","Press the button");
  await byId("lv-stop").click();
  await text("lv-phase","Ready for a job");
  await page.locator("summary",{hasText:"Water temperature trend"}).click();
  await text("lv-water-text","highest");
  await page.locator("#lv-water .trend").waitFor();
  await page.locator("summary",{hasText:"Notifications"}).click();
  await byId("lv-notify").uncheck();
  await text("toast","Notifications are off");
  await shot("live-history");
  stage("job photos, send again, trend and notification settings");

  await page.setViewportSize({width:390,height:844});
  const over=await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
  assert.ok(over<=1,"Live overflows phone width by "+over+" px");
  const unnamed=await page.evaluate(()=>[...document.querySelectorAll("#live button,#live input,#live select")]
    .filter(n=>!(n.textContent.trim()||n.getAttribute("aria-label")||n.labels?.length)).map(n=>n.id));
  assert.deepEqual(unnamed,[]);
  await shot("live-phone");
  stage("phone width and named controls");

  // The dashboard loses the driver during a job. Stop must stay, and must never look successful.
  await byId("lv-file").setInputFiles(file);
  await text("lv-phase","Press the button");
  await drive("to:running");
  await text("lv-phase","Running");
  expected=[503];
  await page.route("**/api/live/state*",route=>route.fulfill({json:{running:false,message:"The live driver did not answer."}}));
  await page.route("**/api/live/action",route=>route.fulfill({status:503,json:{error:"NOT CONFIRMED. The live driver did not answer. If the laser is working, open the lid."}}));
  await text("lv-phase","Contact with the driver is lost");
  assert.ok(await byId("lv-stop").isEnabled());
  await byId("lv-stop").click();
  await text("lv-unconfirmed","NOT CONFIRMED");
  await shot("live-lost");
  stage("lost driver keeps Stop and reports an unconfirmed stop");
}

async function checkDemo(page, url) {
  page.setDefaultTimeout(6800);
  const errors=[];
  page.on("pageerror",error=>errors.push(error.message));
  await page.route("**/api/session",async route=>{
    const response=await route.fetch();
    await route.fulfill({response,json:{...await response.json(),simulated:true}});
  });
  await page.goto(url+"/#live");
  await page.locator("#lv-phase").filter({hasText:"Simulator ready"}).waitFor();
  for (const name of ["live","setup","shop","job"]) {
    await page.locator('button[data-view="'+name+'"]').click();
    assert.equal(await page.locator("#mode-name").textContent(),"SIMULATION");
    assert.match(await page.locator("#mode-text").textContent(),/simulated Laserbox/);
    assert.doesNotMatch(await page.locator("body").innerText(),/Laserbox LIVE|REAL LASER/);
  }
  assert.ok(await page.locator("#pair").isDisabled());
  assert.ok(await page.locator("#design").isDisabled());
  assert.deepEqual(errors,[]);
  console.log("Passed simulation labels and isolation from the live LightBurn profile");
}

async function run(check, ...options) {
  const fixture = spawn(process.env.PYTHON || "python3", ["-B","tests/dashboard_fixture.py","--port","0",...options], {
    cwd: root, env: {...process.env,PYTHONPATH:root}, stdio:["ignore","pipe","inherit"]
  });
  const closed = once(fixture,"close");
  const output = createInterface({input:fixture.stdout});
  let browser, url;
  try {
    const [address] = await Promise.race([
      once(output,"line",{signal:AbortSignal.timeout(10000)}),
      closed.then(()=>{throw Error("Dashboard fixture exited before startup");})
    ]);
    assert.match(address,/^http:\/\/127\.0\.0\.1:\d+$/);
    url=address;
    browser=await chromium.launch({headless:true,args:["--disable-background-networking","--disable-component-update"]});
    const page=await browser.newPage({viewport:{width:1366,height:900},serviceWorkers:"block"});
    await check(page,url);
  } finally {
    output.close();
    try {
      if (browser) await browser.close();
      if (url && fixture.exitCode===null) {
        const session=await fetch(url+"/api/session",{redirect:"error",signal:AbortSignal.timeout(2000)});
        const response=await fetch(url+"/api/quit",{method:"POST",redirect:"error",signal:AbortSignal.timeout(2000),
          headers:{"X-Laserbox-Session":(await session.json()).session}});
        assert.ok(response.ok,"Failed to stop fixture");
        const result=await Promise.race([closed,delay(2500,null,{ref:false})]);
        assert.equal(result?.[0],0,"Dashboard fixture did not exit normally");
      }
    } finally {
      if (fixture.exitCode===null) fixture.kill();
      await closed;
    }
  }
}

Promise.all([run(check), run(checkLive,"--live"), run(checkDemo,"--live")]).catch(error => {console.error(error);process.exitCode=1;});
