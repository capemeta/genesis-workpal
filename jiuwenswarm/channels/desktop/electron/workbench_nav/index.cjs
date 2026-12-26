'use strict';

// Workbench menu-navigation browser primitives (design D-20261224-0905).
// These modules only look (scan), do one step (act), report evidence (verify) and
// guard (safety). Choosing *what* to open is decided by the Python navigation
// engine (jiuwenswarm/genesis_workbench/navigation).

const { scan, listFrames } = require('./scan.cjs');
const { act } = require('./act.cjs');
const { shot } = require('./shot.cjs');
const { verify } = require('./verify.cjs');
const safety = require('./safety.cjs');

module.exports = { act, listFrames, safety, scan, shot, verify };
