// Use installed Playwright by default; local tooling may supply its module path.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE_PATH||'playwright');
const launchOptions={headless:true,timeout:15000};
if(process.env.BROWSER_EXECUTABLE)launchOptions.executablePath=process.env.BROWSER_EXECUTABLE;
module.exports={chromium,launchOptions};
