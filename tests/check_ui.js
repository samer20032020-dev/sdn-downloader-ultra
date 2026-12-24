const fs = require('fs');
const vm = require('vm');

function validateHtmlScripts(filePath, label) {
  if (!fs.existsSync(filePath)) {
    throw new Error(`File not found: ${filePath}`);
  }
  const html = fs.readFileSync(filePath, 'utf8');
  const scripts = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)]
    .map(match => match[1])
    .filter(Boolean);

  if (!scripts.length) {
    throw new Error(`No inline script found in ${label} (${filePath})`);
  }

  scripts.forEach((source, index) => {
    new vm.Script(source, { filename: `${label}-inline-${index}.js` });
  });

  console.log(`✅ ${label} JavaScript parsed successfully (${scripts.length} block)`);
}

function validateJsFile(filePath, label) {
  if (!fs.existsSync(filePath)) {
    throw new Error(`File not found: ${filePath}`);
  }
  const source = fs.readFileSync(filePath, 'utf8');
  new vm.Script(source, { filename: filePath });
  console.log(`✅ ${label} JavaScript parsed successfully`);
}

validateHtmlScripts('ui/index.html', 'PC UI');
validateHtmlScripts('www/index.html', 'Mobile UI');
validateJsFile('www/android_bridge.js', 'Android Bridge');
validateJsFile('extension/background.js', 'Extension Background');
validateJsFile('extension/content.js', 'Extension Content (IDM)');
validateJsFile('extension/popup.js', 'Extension Popup');
