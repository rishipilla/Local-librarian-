import { useState } from 'react';
import AgentGate from './AgentGate';
import './AgentGate.css';

const API_BASE = 'http://127.0.0.1:8000';

export default function App() {
  const [open, setOpen] = useState(true);
  const [decision, setDecision] = useState(null); // 'allow' | 'deny' | null
  const [scope, setScope] = useState('once');
  const [question, setQuestion] = useState('');
  const [messages, setMessages] = useState([]);
  const [loading, setLoading] = useState(false);

  const canChat = decision === 'allow';

  async function askLibrarian(e) {
    e.preventDefault();
    const q = question.trim();
    if (!q || !canChat || loading) return;

    setQuestion('');
    setMessages(prev => [...prev, { role: 'user', text: q }]);
    setLoading(true);

    try {
      const res = await fetch(`${API_BASE}/api/ask`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: q })
      });
      if (!res.ok) {
        const detail = await res.text();
        throw new Error(detail || `Request failed (${res.status})`);
      }
      const data = await res.json();
      setMessages(prev => [
        ...prev,
        {
          role: 'assistant',
          text: data.answer || 'No response.',
          refused: Boolean(data.refused),
          sources: data.refused ? [] : (data.sources || []).slice(0, 2)
        }
      ]);
      if (scope === 'once') {
        setDecision(null); // re-gate after a single-request approval
      }
    } catch (err) {
      setMessages(prev => [...prev, { role: 'assistant', text: String(err), refused: true }]);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div style={{ position: 'fixed', right: 18, top: 18, zIndex: 9999, fontFamily: 'system-ui, sans-serif' }}>
      <button
        type="button"
        onClick={() => setOpen(v => !v)}
        style={{
          background: '#0B0B0B',
          color: '#fafafa',
          border: '1px solid #2b2b30',
          borderRadius: 999,
          padding: '8px 14px',
          cursor: 'pointer',
          fontWeight: 600,
          marginBottom: 8,
          float: 'right'
        }}
      >
        {open ? 'Hide Librarian' : 'Librarian'}
      </button>

      {open && (
        <div style={{ clear: 'both', display: 'flex', flexDirection: 'column', gap: 10, width: 348 }}>
          <AgentGate
            title="Read vault_docs?"
            description="Librarian wants to query your local expo vault."
            decision={decision}
            defaultScope={scope}
            folderColor="#ffbf4a"
            surfaceColor="#19191b"
            color="#fafafa"
            duration={320}
            width={348}
            radius={22}
            onScopeChange={next => setScope(next)}
            onDecision={(next, nextScope) => {
              setDecision(next);
              setScope(nextScope);
            }}
          />

          {canChat && (
            <div
              style={{
                background: '#0B0B0B',
                color: '#fafafa',
                border: '1px solid #26262b',
                borderRadius: 18,
                padding: 12,
                display: 'flex',
                flexDirection: 'column',
                gap: 8,
                maxHeight: 340
              }}
            >
              <div style={{ overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 8, flex: 1 }}>
                {messages.map((m, i) => (
                  <div
                    key={i}
                    style={{
                      fontSize: 13,
                      padding: '8px 10px',
                      borderRadius: 12,
                      background: m.role === 'user' ? '#1f2937' : m.refused ? '#2a1416' : '#16161a'
                    }}
                  >
                    <div>{m.text}</div>
                    {m.sources?.length > 0 && (
                      <div style={{ fontSize: 11, opacity: 0.7, marginTop: 4 }}>
                        {m.sources.map(s => `[${s.filename} • p.${s.page}]`).join(' ')}
                      </div>
                    )}
                  </div>
                ))}
              </div>

              <form onSubmit={askLibrarian} style={{ display: 'flex', gap: 6 }}>
                <input
                  value={question}
                  onChange={e => setQuestion(e.target.value)}
                  placeholder={loading ? 'Thinking…' : 'Ask your vault…'}
                  disabled={loading}
                  style={{
                    flex: 1,
                    background: '#141418',
                    color: '#fafafa',
                    border: '1px solid #2e2e36',
                    borderRadius: 10,
                    padding: '8px 10px'
                  }}
                />
                <button
                  type="submit"
                  disabled={loading}
                  style={{
                    background: '#E50914',
                    color: '#fff',
                    border: 0,
                    borderRadius: 10,
                    padding: '0 12px',
                    cursor: 'pointer',
                    fontWeight: 600
                  }}
                >
                  Ask
                </button>
              </form>
            </div>
          )}
        </div>
      )}
    </div>
  );
}