const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const plugin = fs.readFileSync(process.argv[2], 'utf8');

function runHook(paths) {
  const updates = [];
  const context = {
    input: { Args: { hookContext: { type: 'Scene.Create.Post', id: '42' } } },
    log: { Debug() {}, Info() {} },
    gql: {
      Do(query, variables) {
        if (query.includes('configuration')) {
          return { configuration: { general: { stashes: [{ path: '/data/' }] } } };
        }
        if (query.includes('findScene(')) {
          assert.equal(variables.findSceneId, '42');
          return { findScene: { files: paths.map(path => ({ path })) } };
        }
        if (query.includes('findStudios')) {
          return { findStudios: { count: 0, studios: [] } };
        }
        if (query.includes('sceneUpdate')) {
          updates.push(variables.input);
          return { sceneUpdate: { id: '42' } };
        }
        throw new Error('Unexpected GraphQL operation');
      },
    },
  };
  const result = vm.runInNewContext(`"use strict";\n${plugin}`, context);
  assert.equal(result.Output, 'ok', String(result.Error));
  return updates;
}

const unmatched = '/data/Other Studio/Example/Unmatched.mp4';
const matched = '/data/Specific Studio/Example/Expected Title.mp4';
assert.deepEqual(runHook([unmatched]), []);
const updates = runHook([unmatched, matched]);
assert.equal(updates.length, 1);
assert.equal(updates[0].id, '42');
assert.equal(updates[0].title, 'Expected Title');
