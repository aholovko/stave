'use strict';

// The integration suite's candidate check, tried on status tooltips of both check routings without an editor.

const assert = require('node:assert/strict');
const { test } = require('node:test');

const { assertJudged } = require('./judged.js');

// What the status bar item shows for the fixture package's demo.go with the toy model.
const tail = [
  'backend toy-S (variant S, seed 12, thresholds {"DC": 0.0, "P1": 0.0, "P2": 0.0, "P3": 0.0, "RP": 0.0, "TF": 0.0}), digest fbf2e1a1bdb0',
  'DC advisory unsupported: 1 candidate(s) could not be judged [selector withheld: no_prose]',
  'saved source 1ec4c9d4ab0f, context a726a5038923',
  'Click to open the STAVE output.',
];
const split = [
  'P1–P3 rule: 3 findings',
  'DC: 2 candidates reported, 0 advised, 1 not judged',
  'RP: 1 candidate reported, 1 advised',
  ...tail,
].join('\n');
const all = [
  'P1–P3 rule: 3 findings',
  'P1: 1 candidate reported, 0 advised',
  'P2: 1 candidate reported, 1 advised',
  'P3: 9 candidates reported, 9 advised',
  'DC: 2 candidates reported, 0 advised, 1 not judged',
  'RP: 1 candidate reported, 1 advised',
  ...tail,
].join('\n');

test('accepts the tooltips of the default check routing', () => {
  assertJudged('demo.go', split);
  assertJudged('demo_test.go', 'TF: 1 candidate reported, 1 advised\nsaved source 8ac2bd095cec, context a726a5038923');
});

test('rejects the tooltip of the all check routing, which also counts candidates for P1, P2 and P3', () => {
  assert.throws(() => assertJudged('demo.go', all), /counts candidates for P1, P2, P3, DC, RP, want DC, RP/);
});

test('rejects a judged class that is missing or has no candidates', () => {
  const missing = split.replace('RP: 1 candidate reported, 1 advised\n', '');
  assert.throws(() => assertJudged('demo.go', missing), /counts candidates for DC, want DC, RP/);
  const none = split.replace('RP: 1 candidate reported, 1 advised', 'RP: 0 candidates reported');
  assert.throws(() => assertJudged('demo.go', none), /no RP candidates/);
});
