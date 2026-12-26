#!/usr/bin/env node
// Remove after 2027-03-31. Older runbooks still call this file.
const smoke = require("./public-entry-smoke.cjs");

if (require.main === module) smoke.runCommand();
module.exports = smoke;
