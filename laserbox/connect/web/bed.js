"use strict";
/* One corrected bed photo with an overlay, in bed millimetres from the top left.
   The Live page and every Shop page use it, so a point means the same thing everywhere.

   const bed=bedView(canvas, emptyText);
   await bed.load(bedView.cameraUrl(3));            // corrected live camera, 3 mm material
   bed.overlay(c=>{c.strokeRect(10,10,50,30);});    // c is scaled to mm
   bed.onpoint((x,y)=>…);                           // click or tap, in mm            */
function bedView(canvas,empty){
  const SCALE=4, c=canvas.getContext("2d");
  let image=null, draw=null, problem="", ticket=0;
  canvas.width=bedView.WIDTH*SCALE;canvas.height=bedView.HEIGHT*SCALE;
  function paint(){
    c.setTransform(1,0,0,1,0,0);
    c.fillStyle="#10272a";c.fillRect(0,0,canvas.width,canvas.height);
    if(image)c.drawImage(image,0,0,canvas.width,canvas.height);
    if(empty){empty.hidden=!!(image||draw);const text=problem||"Waiting for a photo.";if(empty.textContent!==text)empty.textContent=text;}
    if(!draw)return;
    c.save();c.scale(SCALE,SCALE);draw(c);c.restore();
  }
  const self={
    paint,
    get image(){return image;},
    clear(text=""){++ticket;image=null;problem=text;paint();},
    overlay(next){draw=next||null;paint();},
    /* Resolves to false when a newer load or clear has replaced this one. */
    async load(url){
      const mine=++ticket;
      try{
        const reply=await fetch(url,{cache:"no-store",signal:AbortSignal.timeout(12000)});
        if(!reply.ok)throw Error((await reply.json()).error||"No photo.");
        const next=await createImageBitmap(await reply.blob());
        if(mine!==ticket)return false;
        image=next;problem="";paint();return true;
      }catch(e){
        if(mine!==ticket)return false;
        image=null;problem=e.message;paint();throw e;
      }
    },
    onpoint(work){
      canvas.onclick=e=>{
        const box=canvas.getBoundingClientRect();
        work((e.clientX-box.left)/box.width*bedView.WIDTH,(e.clientY-box.top)/box.height*bedView.HEIGHT);
      };
    }
  };
  paint();
  return self;
}
bedView.WIDTH=490;bedView.HEIGHT=290;
const tenths=mm=>Math.round(10*Math.min(21,Math.max(0,mm)));
bedView.cameraUrl=mm=>session.camera.replace("snapshot.jpg","editor/"+tenths(mm)+"/snapshot.jpg");
bedView.jobUrl=(id,which,mm)=>"/api/live/jobs/"+id+"/photo?which="+which+"&height="+tenths(mm);
/* Magenta on white reads on wood, acrylic, leather and the empty bed. */
bedView.lines=(c,segments,bounds)=>{
  const path=new Path2D();
  for(const [x,y,u,v] of segments){path.moveTo(x,y);path.lineTo(u,v);}
  c.lineCap="round";
  c.lineWidth=2.25;c.strokeStyle="#ffffffb0";c.stroke(path);
  c.lineWidth=1;c.strokeStyle="#d1006c";c.stroke(path);
  if(!bounds)return;
  const [l,t,r,b]=bounds;
  c.setLineDash([4,3]);
  c.lineWidth=1.75;c.strokeStyle="#000000a0";c.strokeRect(l-2.5,t-2.5,r-l+5,b-t+5);
  c.lineWidth=.75;c.strokeStyle="#fff";c.strokeRect(l-2.5,t-2.5,r-l+5,b-t+5);
  c.setLineDash([]);
};
