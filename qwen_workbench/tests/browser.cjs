let playwright;
try { playwright = require('playwright'); }
catch { playwright = require('../../tools/browser-check/node_modules/playwright'); }
module.exports = playwright;
