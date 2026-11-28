'use strict';

const assert = require('node:assert/strict');

// Classes the model checks in each file under the default check routing.
const judged = {
  'demo.go': ['DC', 'RP'],
  'demo_test.go': ['TF'],
  'external_test.go': ['TF'],
  'incomplete_test.go': ['TF'],
};

// The tooltip must count candidates for exactly these classes, at least one each. A count for another class means
// the server ran under another check routing.
function assertJudged(name, tooltip) {
  const counts = [...tooltip.matchAll(/^(P[1-3]|TF|DC|RP): (\d+) candidates? reported/gm)];
  const found = counts.map(([, id]) => id);
  assert.deepEqual(
    found,
    judged[name],
    `the tooltip counts candidates for ${found.join(', ')}, want ${judged[name].join(', ')}:\n${tooltip}`
  );
  for (const [, id, count] of counts) {
    assert.notEqual(count, '0', `no ${id} candidates in:\n${tooltip}`);
  }
}

module.exports = { assertJudged };
