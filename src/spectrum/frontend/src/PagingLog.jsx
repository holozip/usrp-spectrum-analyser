import {useEffect, useState} from 'react';
import {fetchPagingLog} from './receiverApi.js';

export function PagingLog({revision, decoding}) {
  const [messages, setMessages] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const {signal} = controller;
    let retry;

    async function load() {
      try {
        const log = await fetchPagingLog(signal);
        if (signal.aborted) return;
        setMessages(log.messages);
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
  }, [revision]);

  return <div className="paging-log" aria-labelledby="paging-heading">
    <h3 id="paging-heading">Pager messages</h3>
    {failed && <p role="alert">Could not load pager messages. Retrying…</p>}
    {messages?.length ? <ol aria-label="Received pager messages">
      {messages.map(message => {
        const received = new Date(message.received_at);
        return <li key={message.id}>
          <div className="paging-message-header">
            <time dateTime={message.received_at} title={received.toLocaleString()}>{received.toLocaleTimeString()}</time>
            <span>{message.frequency_hz / 1e6} MHz</span>
            <strong>{message.protocol} {message.baud}</strong>
            <span>Capcode {message.address}</span>
            {message.function != null && <span>Function {message.function}</span>}
          </div>
          <pre className="paging-message-text">{message.text || (message.kind === 'tone_only'
            ? 'Tone only' : message.kind.replaceAll('_', ' '))}</pre>
        </li>;
      })}
    </ol> : messages && <p>{decoding ? 'Waiting for pager messages…' : 'No pager messages received.'}</p>}
  </div>;
}
