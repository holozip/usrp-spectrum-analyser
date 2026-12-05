const DATABASE = 'spectrum-display-history';
const STORE = 'blocks';
const STALE_AGE = 24 * 60 * 60 * 1000;

function openDatabase(factory) {
  return new Promise((resolve, reject) => {
    const request = factory.open(DATABASE, 1);
    let blocked = false;
    request.onblocked = () => {
      blocked = true;
      reject(new Error('Display history database is busy'));
    };
    request.onerror = () => reject(request.error);
    request.onupgradeneeded = () => {
      const store = request.result.createObjectStore(STORE, {keyPath: ['session', 'number']});
      store.createIndex('savedAt', 'savedAt');
    };
    request.onsuccess = () => {
      const database = request.result;
      if (blocked) {
        database.close();
        return;
      }
      database.onversionchange = () => database.close();
      resolve(database);
    };
  });
}

function pruneAbandonedBlocks(database) {
  const transaction = database.transaction(STORE, 'readwrite');
  const store = transaction.objectStore(STORE);
  const expired = IDBKeyRange.upperBound(Date.now() - STALE_AGE);
  const request = store.index('savedAt').openKeyCursor(expired);
  request.onsuccess = () => {
    const cursor = request.result;
    if (cursor) {
      store.delete(cursor.primaryKey);
      cursor.continue();
    }
  };
}

function complete(transaction) {
  return new Promise((resolve, reject) => {
    transaction.oncomplete = resolve;
    transaction.onabort = () => reject(transaction.error ?? new Error('Display history transaction aborted'));
  });
}

export function createSweepHistoryStorage() {
  let factory;
  try {
    factory = globalThis.indexedDB;
  } catch {
    return null;
  }
  if (!factory) return null;

  const session = crypto.getRandomValues(new Uint32Array(4)).join('-');
  let connection;
  let closed = false;

  function connect() {
    connection ??= openDatabase(factory).then(database => {
      pruneAbandonedBlocks(database);
      return database;
    });
    return connection;
  }

  return {
    async write(block, oldestBlock) {
      const database = await connect();
      if (closed) return;
      const transaction = database.transaction(STORE, 'readwrite');
      const store = transaction.objectStore(STORE);
      store.put({...block, session, savedAt: Date.now()});
      if (oldestBlock > 0) store.delete(IDBKeyRange.bound([session, 0], [session, oldestBlock], false, true));
      await complete(transaction);
    },
    async read(number) {
      const database = await connect();
      if (closed) return undefined;
      const transaction = database.transaction(STORE, 'readonly');
      const request = transaction.objectStore(STORE).get([session, number]);
      await complete(transaction);
      return request.result;
    },
    async close() {
      closed = true;
      if (!connection) return;
      const database = await connection;
      try {
        const transaction = database.transaction(STORE, 'readwrite');
        transaction.objectStore(STORE).delete(IDBKeyRange.bound([session, 0], [session, Infinity]));
        // Closing waits for transactions already started, even during pagehide.
        const deleted = complete(transaction);
        database.close();
        await deleted;
      } finally {
        database.close();
      }
    },
  };
}
