import { createHash } from 'node:crypto';
import type { Manifest } from './manifest.js';

export type MessageLanguage = 'fr' | 'darija-dz' | 'fr-darija';
export interface MessageRequest {
  version: 1;
  fingerprint: string;
  language: MessageLanguage;
  instructions: string;
  steps: { step_id: number; title: string; changes: {path: string; action: string; old_path?: string}[] }[];
}

function fingerprint(manifest: Manifest): string {
  return createHash('sha256').update(JSON.stringify(manifest)).digest('hex');
}

function assertUniqueSteps(manifest: Manifest): void {
  const seen = new Set<number>();
  for (const step of manifest.steps) {
    if (!Number.isSafeInteger(step.step_id) || seen.has(step.step_id)) {
      throw new Error('Manifest has invalid or duplicate step IDs');
    }
    seen.add(step.step_id);
  }
}

export function exportMessageRequest(manifest: Manifest, language: MessageLanguage = 'fr-darija'): MessageRequest {
  assertUniqueSteps(manifest);
  if (!['fr', 'darija-dz', 'fr-darija'].includes(language)) {
    throw new Error('Unsupported message language');
  }
  return {
    version: 1,
    fingerprint: fingerprint(manifest),
    language,
    instructions: 'Return JSON with version, fingerprint, and messages (each with step_id and commit_message). Copy the fingerprint exactly. Write concise, accurate commit messages in the selected language. Describe only the supplied changes. Do not add, delete or reorder steps or change code, authors or dates. These messages belong to a reconstructed history.',
    steps: manifest.steps.map(step => ({
      step_id: step.step_id,
      title: step.title,
      changes: step.code_changes.map(({path, action, old_path}) => ({path, action, ...(old_path === undefined ? {} : {old_path})})),
    })),
  };
}

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function exactKeys(value: Record<string, unknown>, expected: string[]): boolean {
  const keys = Object.keys(value);
  return keys.length === expected.length && expected.every(key => Object.prototype.hasOwnProperty.call(value, key));
}

export function importMessageResponse(manifest: Manifest, response: unknown): Manifest {
  assertUniqueSteps(manifest);
  if (!record(response) || !exactKeys(response, ['version', 'fingerprint', 'messages']) ||
      response.version !== 1 || response.fingerprint !== fingerprint(manifest) || !Array.isArray(response.messages)) {
    throw new Error('Invalid or stale message response');
  }
  const expected = new Set(manifest.steps.map(step => step.step_id));
  const messages = new Map<number, string>();
  for (const item of response.messages) {
    if (!record(item) || !exactKeys(item, ['step_id', 'commit_message']) ||
        typeof item.step_id !== 'number' || !expected.has(item.step_id) || messages.has(item.step_id) ||
        typeof item.commit_message !== 'string') {
      throw new Error('Invalid, unknown or duplicate message step');
    }
    const msg = item.commit_message.trim();
    if (!msg || msg.length > 200 || /[\u0000-\u001f\u007f\u2028\u2029]/u.test(item.commit_message)) {
      throw new Error('Commit message must be one nonempty line, at most 200 characters');
    }
    messages.set(item.step_id, msg);
  }
  if (messages.size !== expected.size) throw new Error('Response is missing step IDs');
  return {
    ...manifest,
    steps: manifest.steps.map(step => ({...step, commit_message: messages.get(step.step_id)!})),
  };
}
