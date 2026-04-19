const fs = require('fs');
const path = require('path');

async function runLighthouse(url, outputPath) {
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });

  const lighthouse = (await import('lighthouse')).default;
  const chromeLauncher = await import('chrome-launcher');

  const chrome = await chromeLauncher.launch({
    chromeFlags: ['--headless']
  });

  
  const desktopConfig = (await import('lighthouse/core/config/desktop-config.js')).default;

  const options = {
    port: chrome.port,
    onlyCategories: ['accessibility'],
    output: 'json',
    logLevel: 'silent'
  };

  const runnerResult = await lighthouse(url, options, desktopConfig);

  await chrome.kill();

  fs.writeFileSync(
    outputPath,
    JSON.stringify(runnerResult.lhr, null, 2)
  );

  console.log(`Lighthouse results saved to ${outputPath}`);
}

if (require.main === module) {
  const url = process.argv[2];
  const outputPath = process.argv[3];

  if (!url || !outputPath) {
    console.error("Usage: node run_lighthouse.js <URL> <OUTPUT_PATH>");
    process.exit(1);
  }

  runLighthouse(url, outputPath);
}

module.exports = runLighthouse;
