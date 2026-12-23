const {chromium}=require("playwright");
// node shot.cjs out port lang theme width path [email pass]
(async()=>{const [,,out,port,lang,theme,width,url="/",email="demopro@portfolio.local",pass="demopro12345",scale="1"]=process.argv;
const b=await chromium.launch(); const c=await b.newContext({viewport:{width:+width,height:900},deviceScaleFactor:+scale,colorScheme:theme});
await c.addInitScript(([l,t])=>{localStorage.setItem("lang",l);localStorage.setItem("portfolio.theme",t)},[lang,theme]);
const p=await c.newPage(); const errs=[]; p.on("pageerror",e=>errs.push(e.message)); p.on("console",m=>m.type()==="error"&&errs.push(m.text()+m.location().url));
const base=`http://localhost:${port}`; await p.goto(base+"/login");
await p.fill('input[type=email]',email); await p.fill('input[type=password]',pass); await p.press('input[type=password]',"Enter");
await p.waitForSelector('[data-testid=scope-account]',{timeout:20000}); await p.goto(base+url); await p.waitForTimeout(3500);
const h=await p.evaluate(()=>document.documentElement.scrollHeight); for(let y=0;y<h;y+=600){await p.evaluate(y=>window.scrollTo(0,y),y);await p.waitForTimeout(150)}
await p.evaluate(()=>window.scrollTo(0,0)); await p.waitForTimeout(500);
await p.screenshot({path:out,fullPage:true});
console.log(out,"sideways:",await p.evaluate(()=>document.documentElement.scrollWidth-innerWidth),"errors:",errs.slice(0,5)); await b.close()})();
