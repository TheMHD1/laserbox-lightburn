"use strict";
/* Shop pages plug in here. A file named shop-NAME.js in this folder is loaded by itself and calls:

   shop.register({id:"quote", title:"Quote",
     build(box){…},            // once, fills an empty <section>
     show(visible){…}});       // optional

   shop.call("quote/price",{…}) posts JSON to the Python route of that name in laserbox/shop/web.py. */
const shop=(()=>{
  const pages=[];
  let open=null, visible=false;
  function choose(page){
    if(open&&open!==page)open.show?.(false);
    open=page;
    for(const p of pages){
      p.box.hidden=p!==page;p.tab.setAttribute("aria-pressed",String(p===page));
    }
    if(page&&!page.built){page.built=true;page.build(page.box);}
    page?.show?.(visible);
  }
  function register(page){
    if(!/^[a-z][a-z0-9-]{0,30}$/.test(page.id)||pages.some(p=>p.id===page.id))throw Error("Shop page name "+page.id);
    page.box=el("section","");page.box.id="shop-"+page.id;page.box.setAttribute("aria-label",page.title);page.box.hidden=true;
    page.tab=el("button",page.title);page.tab.setAttribute("aria-pressed","false");page.tab.onclick=()=>choose(page);
    pages.push(page);
    $("shop-tabs").append(page.tab);$("shop").append(page.box);
    document.querySelector('[data-view="shop"]').hidden=false;
    if(visible&&!open)choose(page);
  }
  function show(now){
    if(now===visible)return;
    visible=now;
    if(now&&!open&&pages.length)return choose(pages[0]);
    open?.show?.(now);
  }
  async function init(){
    try{
      for(const name of (await query("/api/shop")).scripts){
        const script=document.createElement("script");script.src="/"+name;script.async=false;document.head.append(script);
      }
    }catch{/* The rest of the workspace does not depend on the shop tools. */}
  }
  return {init,register,show,call:(name,data={},ms=30000)=>query("/api/shop/"+name,JSON.stringify(data),ms)};
})();
