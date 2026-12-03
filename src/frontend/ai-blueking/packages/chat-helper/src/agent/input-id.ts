let sequence = 0;

/** Message correlation only: these IDs are not credentials or authorization tokens. */
export const createInputId = (): string => {
  const cryptoApi = globalThis.crypto;
  if (typeof cryptoApi?.randomUUID === 'function') {
    return cryptoApi.randomUUID();
  }
  // getRandomValues is also available in browsers that restrict randomUUID to HTTPS.
  if (typeof cryptoApi?.getRandomValues === 'function') {
    const bytes = cryptoApi.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
  }
  // Legacy WebViews can omit Web Crypto entirely; retain per-instance uniqueness.
  sequence += 1;
  return `steer_${Date.now().toString(36)}_${sequence.toString(36)}_${Math.random().toString(36).slice(2)}`;
};
