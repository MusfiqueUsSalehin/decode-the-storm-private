// Offline render of the bundled Viewer with captions. No change to the source or replay data.
const {chromium} = require("playwright");
const fs = require("fs"), path = require("path"), {once} = require("events");
const root = path.resolve(__dirname,"..");
const story=JSON.parse(fs.readFileSync(path.join(__dirname,"story.json")));
const replay={};
for(const m of ["valley","frontier","cold","gale"]) replay[m]=JSON.parse(fs.readFileSync(path.join(root,"video/replays/our_"+m+".json")));
const fps=12, seconds=10;
const buildDir=path.join(__dirname,"build");
fs.mkdirSync(buildDir,{recursive:true});
const test=process.argv[2]!=="render";
async function main(){
  let html = fs.readFileSync(path.join(root,"viewer/index.html"),"utf8");
  let assets = fs.readFileSync(path.join(root,"viewer/pixel_assets.js"),"utf8");
  html=html.replace('<script src="pixel_assets.js"></script>',()=>'<script>'+assets+'</script>');
  const last = html.lastIndexOf("state.rafId = requestAnimationFrame(tickLoop);");
  if(last<0) throw Error("No viewer found");
  html=html.slice(0,last)+"window.videoAPI={state,els,loadReplayIntoSlot,setTick,renderSlotCanvas,PIX,PIX_READY,updateUI};"+html.slice(last+"state.rafId = requestAnimationFrame(tickLoop);".length);
  const browser=await chromium.launch({headless:true,channel:process.env.BROWSER_CHANNEL || "chrome",args:["--disable-background-timer-throttling","--disable-gpu"]});
  try {
    const page=await browser.newPage({viewport:{width:1600,height:900},deviceScaleFactor:1});
    await page.route(/^https?:/,route=>route.abort());
    page.on("pageerror",e=>console.error("Viewer error",String(e)));
    await page.setContent(html);
    await page.waitForFunction(()=>window.videoAPI && window.videoAPI.PIX_READY.scout_0);
    const problems = await page.evaluate(({replay,story,seconds,fps})=>{
      const {state,els,loadReplayIntoSlot,setTick,renderSlotCanvas,PIX,updateUI}=window.videoAPI;
      state.videoMode=true;
      state.sfxEnabled=false;
      updateUI();
      const live=els.canvasA;
      document.body.appendChild(live);
      live.style.cssText="display:block!important;position:fixed!important;top:0!important;left:0!important;width:766px!important;height:766px!important;max-width:none!important;max-height:none!important";
      const out=document.createElement("canvas");out.width=1600;out.height=900;
      const ctx=out.getContext("2d",{alpha:false});
      const ink="#f3f3e9", green="#77efd2",gold="#ffce54",muted="#a6bbbe",dim="#729193",line="#335053",bg="#0b1d21",night="#122a2e";
      let prevKey="", issues=[];
      function rect(x,y,w,h,c){ctx.fillStyle=c;ctx.fillRect(x,y,w,h)}
      function circle(x,y,r,c,w=0){ctx.beginPath();ctx.arc(x,y,r,0,2*Math.PI);if(w){ctx.strokeStyle=c;ctx.lineWidth=w;ctx.stroke()}else{ctx.fillStyle=c;ctx.fill()}}
      function segment(x,y,a,b,c,w){ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(a,b);ctx.strokeStyle=c;ctx.lineWidth=w;ctx.stroke()}
      function font(size,bold=false,mono=false){ctx.font=(bold?"700 ":"400 ")+size+"px "+(mono?"Consolas":"Segoe UI")}
      function text(s,x,y,size,c=ink,bold=false,mono=false,align="left"){font(size,bold,mono);ctx.fillStyle=c;ctx.textAlign=align;ctx.textBaseline="alphabetic";ctx.fillText(s,x,y)}
      function lines(s,maxW,size,bold){
        font(size,bold);const a=[];let l="";
        for(let w of s.split(" ")){if(ctx.measureText(l+" "+w).width>maxW&&l){a.push(l);l=w}else l=(l?l+" ":"")+w}
        a.push(l);return a;
      }
      function wrap(s,x,y,width,size,lh,c,bold=false){
        let a=lines(s,width,size,bold);
        for(let l of a){text(l,x,y,size,c,bold);y+=lh}
        return y;
      }
      function sprite(name,x,y,size){
        if(PIX[name]){ctx.imageSmoothingEnabled=false;ctx.drawImage(PIX[name],x,y,size,size)}
      }
      function showFleet(p){
        text("DRAFT  /  1,000 CREDITS",80,175,23,muted,true,true);
        [["scout","Scout","42 u/t","4 kg",4],["runner","Runner","32 u/t","7.5 kg",3],["heavy","Heavy","22 u/t","16 kg",2]].forEach(([name,cl,sp,kg,n],j)=>{
          let y=252+154*j;
          rect(80,y-44,657,1,line);
          sprite(name+"_"+(Math.floor(p*30)%2),80,y-15,102);
          text(cl,220,y+19,34,ink,true);text(sp+"    "+kg,220,y+62,23,muted,false,true);
          for(let i=0;i<n;i++)rect(475+i*40,y+8,30,42,[green,gold,"#fc9663"][j]);
          text("× "+n,730,y+47,38,ink,true,true,"right");
        });
        rect(80,682,657,1,line);
        text("950 spent",80,757,40,green,true);text("9 drones",730,757,33,ink,true,false,"right");
      }
      function shape(p){
        text("ROUTE GEOMETRY  /  ILLUSTRATION",80,169,22,muted,true,true);
        let x=401,y=435,r=130;
        for(let i=0;i<16;i++){const a=i*Math.PI/8;circle(x+r*Math.cos(a),y+r*Math.sin(a),6,muted)}
        circle(x,y,r,"#3a7979",2);circle(x,y,9,gold);
        text("DROP",x,y-22,20,gold,true,true,"center");
        let a=9*Math.PI/8,px=x+r*Math.cos(a),py=y+r*Math.sin(a);
        const start=[111,354],end=[682,252];
        ctx.setLineDash([8,8]);segment(...start,x,y,dim,3);segment(x,y,...end,dim,3);ctx.setLineDash([]);
        circle(...start,7,ink);circle(...end,9,ink);
        text("HERE",86,315,20,ink,true,true);text("NEXT",682,218,20,ink,true,true,"center");
        let t=1-Math.cos(Math.min(1,p*1.7)*Math.PI/2);
        a=9*Math.PI/8+t*Math.PI/2;px=x+r*Math.cos(a);py=y+r*Math.sin(a);
        segment(...start,px,py,green,5);segment(px,py,...end,green,5);circle(px,py,12,green);
        text("16 candidate points",80,687,39,green,true);text("20-unit drop radius   /   25-unit dock radius",80,740,24,ink,false,true)
      }
      function table(key,p){
        let pub=key==="public";
        let rows=pub?[["Valley Ops",627.23,710.72],["Gale Corridor",665.66,705.65],["Cold Chain",682.19,680.69],["Frontier Relay",595.15,636.77],["Weighted set",628.34,669.45]]:[["Fresh maps",607.39,620.13],["Burst demand",542.60,566.78]];
        text(pub?"PUBLIC MAPS":"HELD OUT  /  21 MAPS PER SET",74,168,23,muted,true,true);
        text("BEFORE",418,234,23,muted,true,true,"right");text("AFTER",568,234,23,green,true,true,"right");text("CHANGE",748,234,23,muted,true,true,"right");
        rows.forEach(([label,old,now],i)=>{
          let y=312+i*98;if(pub&&i===4)y+=38;
          let d=now-old;rect(74,y-51,678,1,line);text(label,74,y,29,ink,true);
          text(old.toFixed(2),418,y,32,muted,true,true,"right");text(now.toFixed(2),568,y,32,green,true,true,"right");
          text((d>0?"+":"")+d.toFixed(2),748,y,31,d>0?green:gold,true,true,"right");
          rect(74,y+20,Math.min(676,Math.abs(d)*(pub?7.5:22))*Math.min(1,p*3),5,d>0?green:gold)
        });
        if(!pub){
          text("INDIVIDUAL WINS",74,531,22,muted,true,true);
          for(let j=0;j<2;j++){let y=589+j*80;for(let i=0;i<21;i++)rect(74+24*i,y,16,30,i<[16,17][j]?green:"#315359");
            text([16,17][j]+" / 21",746,y+25,28,ink,true,true,"right")}
          text("Fresh maps first, then burst demand",74,761,23,muted);
        }
      }
      window.paint=(idx,n,test)=>{
        const [key,start,end,focus,kicker,title,body,detail]=story[idx];
        const p=n/(fps*seconds-1);
        const time=start+(end-start)*Math.min(1,p*1.075);
        const tick=Math.floor(time);
        const fr=replay[key]?.frames[tick];
        const inMap=!!fr;
        rect(0,0,1600,900,bg);
        rect(0,0,1600,7,"#223e42");rect(0,0,1600*(idx+p)/story.length,7,green);
        sprite("scout_0",48,21,51);
        text("DECODE THE STORM",114,56,23,ink,true,true);text(" /  FINAL ROUND",334,56,22,dim,true,true);
        let total=Math.floor(idx*seconds+n/fps);
        text(String(Math.floor(total/60)).padStart(2,"0")+":"+String(total%60).padStart(2,"0")+"   /   04:00",1545,56,22,muted,true,true,"right");
        rect(54,84,1491,1,line);
        rect(54,111,716,716,night);
        if(inMap){
          if(key!==prevKey){
            loadReplayIntoSlot("A",replay[key]);prevKey=key;
          }
          state.selection=focus?{slot:"A",kind:"drone",id:focus}:null;
          state.playing=true;
          state.playHead=time;state.tick=tick;state.animPhase=total+n%fps/fps;
          renderSlotCanvas(live,state.slots.A);
          const d=focus?fr.drones.find(d=>d.id===focus):null;
          ctx.imageSmoothingEnabled=true;
          ctx.drawImage(live,16,16,734,734,54,111,716,716);
          if(d){
            let nd=replay[key].frames[Math.min(239,tick+1)].drones.find(q=>q.id===focus);
            let px=54+(d.x+(nd.x-d.x)*(time-tick))*.716,py=111+(d.y+(nd.y-d.y)*(time-tick))*.716;
            circle(px,py,31+3*Math.sin(6*p*Math.PI),"#122322",7);
            circle(px,py,31+3*Math.sin(6*p*Math.PI),gold,4);
          }
          text(replay[key].scenario_name.toUpperCase()+"   /   TICK "+String(tick).padStart(3,"0"),54,866,21,muted,true,true);
          text("VIEWER 02",770,866,21,dim,true,true,"right");
          let cols=d?[["DRONE",d.id],["CARGO",d.payload_weight.toFixed(1)+" kg"],["BATTERY",d.battery.toFixed(1)]]
                    :[["DELIVERED",fr.stats.delivered_orders],["ON TIME",fr.stats.ontime_orders],["CRASHES",fr.stats.crashed_drones]];
          for(let i=0;i<3;i++){let x=845+i*234;text(cols[i][0],x,771,21,muted,true,true);text(cols[i][1],x,820,37,i===0?gold:ink,true,true)}
        }else{
          if(key==="geometry")shape(p);else if(key==="fleet")showFleet(p);else table(key,p);
          text(key==="fleet"?"VALLEY OPS    /    COLD CHAIN SURGE":key==="geometry"?"WIND AND HAZARDS CHECKED SEPARATELY":"SCORE   /   70% MEAN  +  30% MINIMUM",54,866,21,muted,true,true);
          text(key==="fleet"?"A Scout costs 80 credits.":key==="geometry"?"The controller also checks battery.":key==="public"?"Three of four maps improved.":"Two different demand patterns.",844,790,30,green,true);
        }
        text(String(idx+1).padStart(2,"0")+"    /    "+kicker,844,161,24,green,true,true);
        let size=60;while(lines(title,684,size,true).length>2&&size>43)size-=2;
        let y=wrap(title,842,246,694,size,size*1.08,ink,true)+17;
        let bodySize=34, count;
        do{count=lines(body,675,bodySize,false).length;if(y+(count-1)*bodySize*1.29<574)break;bodySize--}while(bodySize>24);
        y=wrap(body,845,y,675,bodySize,bodySize*1.29,"#e1ebea");
        let dy=Math.max(623,y+8);
        let noteSize=28;
        while(lines(detail,659,noteSize,true).length>2&&noteSize>24)noteSize--;
        rect(845,dy-22,4,lines(detail,659,noteSize,true).length*(noteSize+7),gold);
        let bottom=wrap(detail,867,dy,659,noteSize,noteSize+7,gold,true);
        if(bottom>735||bodySize<28)issues.push([idx,bottom,bodySize]);
        rect(845,722,695,1,line);
        if(test){const small=document.createElement("canvas");small.width=864;small.height=486;small.getContext("2d").drawImage(out,0,0,864,486);return [small.toDataURL("image/jpeg",.92).split(",")[1],issues.splice(0)]}
        return [out.toDataURL("image/jpeg",.93).split(",")[1],issues.splice(0)]
      };
      return Object.keys(PIX).length
    },{replay,story,fps,seconds});
    console.log("assets",problems);
    let enc,done;
    if(!test){
      const dest=path.join(buildDir,"Decode-the-Storm.mp4");
      enc=require("child_process").spawn("ffmpeg",["-loglevel","error","-y","-f","image2pipe","-framerate",String(fps),"-vcodec","mjpeg","-i","pipe:0","-an","-vcodec","libopenh264","-threads","4","-profile:v","high","-b:v","2300k","-g","60","-pix_fmt","yuv420p","-movflags","+faststart",dest],{windowsHide:true,stdio:["pipe","ignore","inherit"]});
      done=once(enc,"close")
    }
    for(let i=0;i<story.length;i++){
      for(let n=test?56:0;n<seconds*fps;n++){
        const [b,issues]=await page.evaluate(arg=>window.paint(...arg),[i,n,test]);
        if(issues.length&&(test||!n))console.log("Layout",issues);
        if(test){fs.writeFileSync(path.join(buildDir,"shot"+i+".jpg"),Buffer.from(b,"base64"));break}
        if(!enc.stdin.write(Buffer.from(b,"base64")))await once(enc.stdin,"drain");
      }
      if(!test)console.log("Rendered",i+1,story[i][5])
    }
    if(enc){enc.stdin.end();if((await done)[0]!==0)throw Error("Video encode failed")}
  }finally{await browser.close()}
}
main().catch(e=>{console.error(e);process.exitCode=1});
