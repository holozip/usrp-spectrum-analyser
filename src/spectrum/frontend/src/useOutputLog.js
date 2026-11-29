import {useEffect, useState} from 'react';

export function useOutputLog(fetchLog, revision, receiverId, enabled) {
  const [log, setLog] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!enabled || revision == null) return;
    const controller = new AbortController();
    const {signal} = controller;
    let retry;

    async function load() {
      try {
        const {messages} = await fetchLog(signal);
        if (signal.aborted) return;
        setLog({receiverId, messages});
        setFailed(false);
      } catch {
        if (signal.aborted) return;
        setFailed(true);
        retry = setTimeout(load, 1000);
      }
    }

    void load();
    return () => {
      controller.abort();
      clearTimeout(retry);
    };
  }, [fetchLog, revision, receiverId, enabled]);

  return {messages: log && log.receiverId === receiverId ? log.messages : null, failed};
}
