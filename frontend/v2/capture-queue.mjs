// Entries on their way to the server. An entry is written to this device before
// anything is sent and leaves only once the server confirms it, so a dropped
// connection, an expired session or a closed tab never loses one. Each entry
// carries its own id; the server recognises a repeat, so resending is safe.
const KEY = "disclosure-capture-queue";

export function createQueue({ storage, send, onChange = () => {} }) {
  let memory = null; // used when storage is unavailable (private mode, quota)
  let flushing = null;

  function read() {
    if (memory) return [...memory];
    try {
      const items = JSON.parse(storage.getItem(KEY) || "[]");
      return Array.isArray(items) ? items : [];
    } catch { return []; }
  }
  function write(items) {
    try {
      storage.setItem(KEY, JSON.stringify(items));
      memory = null;
    } catch { memory = items; }
    onChange(items);
  }
  const drop = (id) => write(read().filter((item) => item.id !== id));

  /** Send one entry. Returns the server's answer, or null when it has to wait. */
  async function deliver(entry) {
    try {
      const result = await send(entry);
      drop(entry.id);
      return result;
    } catch (error) {
      // 4xx other than sign-in, timeout or rate limits: resending the same thing cannot help.
      // Keep the text and show why instead of dropping it or retrying for ever.
      const refused = error.status >= 400 && error.status < 500 && ![401, 403, 408, 429].includes(error.status);
      if (refused) write(read().map((item) => (item.id === entry.id ? { ...item, error: error.message } : item)));
      return null;
    }
  }

  return {
    items: read,
    remove: drop,
    /** Store on this device first, then try to send it. */
    add(entry) {
      write([...read(), entry]);
      return deliver(entry);
    },
    /** Send everything still waiting, oldest first. Stops at the first connection failure. */
    flush() {
      flushing ||= (async () => {
        let sent = 0;
        for (const entry of read()) {
          if (entry.error) continue;
          if (await deliver(entry)) sent += 1;
          else if (!read().find((item) => item.id === entry.id)?.error) break;
        }
        return sent;
      })().finally(() => { flushing = null; });
      return flushing;
    },
  };
}
