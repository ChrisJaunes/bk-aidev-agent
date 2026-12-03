import { afterEach, describe, expect, it, vi } from 'vitest';

import { createInputId } from './input-id';

afterEach(() => vi.unstubAllGlobals());

describe('steer input IDs', () => {
  it('uses randomUUID when the browser supports it', () => {
    vi.stubGlobal('crypto', { randomUUID: () => 'native-id' });
    expect(createInputId()).toBe('native-id');
  });

  it('uses random bytes when randomUUID is unavailable', () => {
    const getRandomValues = vi.fn((bytes: Uint8Array) => bytes.fill(7));
    vi.stubGlobal('crypto', { getRandomValues });
    expect(createInputId()).toBe('07'.repeat(16));
    expect(getRandomValues).toHaveBeenCalledOnce();
  });

  it('generates distinct IDs without Web Crypto even at the same timestamp', () => {
    vi.stubGlobal('crypto', undefined);
    vi.spyOn(Date, 'now').mockReturnValue(123);
    vi.spyOn(Math, 'random').mockReturnValue(0.5);
    try {
      const ids = Array.from({ length: 128 }, createInputId);
      expect(new Set(ids).size).toBe(128);
      expect(ids.every(id => id.length > 0 && id.length <= 128)).toBe(true);
    } finally {
      vi.restoreAllMocks();
    }
  });
});
