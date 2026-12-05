import { describe, it, expect } from 'vitest';
import { exportMessageRequest, importMessageResponse } from '../src/engine/message-exchange.js';
import type { Manifest } from '../src/engine/manifest.js';

const manifest: Manifest = {
  spec_version: '2.1',
  project_metadata: {name: 'fixture', scope_type: 'FULL', target_commit: 'a'.repeat(40), scoped_paths: ['src']},
  steps: [
    {step_id: 1, title: 'Add parser', commit_message: 'Add parser', explanation: {markdown: 'Parser'}, code_changes: [{path: 'src/parser.ts', action: 'CREATE', content: 'export const n = 1;'}]},
    {step_id: 2, title: 'Add tests', commit_message: 'Add tests', explanation: {markdown: 'Tests'}, code_changes: [{path: 'src/parser.test.ts', action: 'CREATE', content: 'test();'}]},
  ],
};
const request = exportMessageRequest(manifest);
const response = {version: 1, fingerprint: request.fingerprint, messages: [{step_id: 2, commit_message: 'zid les tests'}, {step_id: 1, commit_message: 'ajout du parser'}]};

describe('offline message exchange', () => {
  it('is deterministic and exports no source content', () => {
    expect(exportMessageRequest(manifest)).toEqual(request);
    expect(request.language).toBe('fr-darija');
    expect(JSON.stringify(request)).not.toContain('export const n');
  });
  it('applies by ID without changing source or order', () => {
    const result = importMessageResponse(manifest, response);
    expect(result.steps.map(s => s.commit_message)).toEqual(['ajout du parser', 'zid les tests']);
    expect(result.steps.map(s => s.code_changes)).toEqual(manifest.steps.map(s => s.code_changes));
    expect(manifest.steps[0].commit_message).toBe('Add parser');
  });
  it('rejects missing, duplicate, unknown and stale entries', () => {
    expect(() => importMessageResponse(manifest, {...response, messages: response.messages.slice(1)})).toThrow();
    expect(() => importMessageResponse(manifest, {...response, messages: [response.messages[0], response.messages[0]]})).toThrow();
    expect(() => importMessageResponse(manifest, {...response, messages: [{step_id: 3, commit_message: 'oops'}]})).toThrow();
    expect(() => importMessageResponse(manifest, {...response, fingerprint: 'invalid'})).toThrow();
  });
  it('rejects extra fields and multiline messages', () => {
    expect(() => importMessageResponse(manifest, {...response, author: 'someone'})).toThrow();
    expect(() => importMessageResponse(manifest, {...response, messages: [{step_id: 1, commit_message: 'bad\nline'}, response.messages[0]]})).toThrow();
  });
});
