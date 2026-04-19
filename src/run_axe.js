const { chromium } = require('playwright');
const AxeBuilder = require('@axe-core/playwright').default;
const fs = require('fs');
const path = require('path');

const ROOT_DIR = path.resolve(__dirname, "..");
const DATA_DIR = path.join(ROOT_DIR, "..", "data");
const REPORT_DIR = path.join(DATA_DIR, "reports");

async function runAxe(url, outputPath) {

  // Ensure parent folder exists
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });

  const browser = await chromium.launch();
  const context = await browser.newContext();
  const page = await context.newPage();

  await page.goto(url, { waitUntil: "domcontentloaded", timeout: 180000 });
  await page.waitForTimeout(1500);

  const results = await new AxeBuilder({ page }).analyze();

  await browser.close();

  fs.writeFileSync(outputPath, JSON.stringify(results, null, 2));
  console.log(`Axe results saved to ${outputPath}`);
}

if (require.main === module) {
  const url = process.argv[2];
  const outputPath = process.argv[3];

  if (!url || !outputPath) {
    console.error("Usage: node run_axe.js <URL> <OUTPUT_PATH>");
    process.exit(1);
  }

  runAxe(url, outputPath);
}

module.exports = runAxe;
