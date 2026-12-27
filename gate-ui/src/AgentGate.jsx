import { useState } from 'react';

export default function AgentGate({
  title,
  description,
  decision,
  defaultScope,
  onScopeChange,
  onDecision,
}) {
  const [scope, setScope] = useState(defaultScope || 'once');

  function changeScope(nextScope) {
    setScope(nextScope);
    onScopeChange?.(nextScope);
  }

  return (
    <section className="agent-gate" aria-label="Librarian permission request">
      <div className="agent-gate__copy">
        <div className="agent-gate__title">{title}</div>
        <div className="agent-gate__description">{description}</div>
      </div>

      <fieldset className="agent-gate__scopes">
        <legend>Permission scope</legend>
        <label>
          <input
            type="radio"
            name="agent-gate-scope"
            value="once"
            checked={scope === 'once'}
            onChange={() => changeScope('once')}
          />
          Just once
        </label>
        <label>
          <input
            type="radio"
            name="agent-gate-scope"
            value="session"
            checked={scope === 'session'}
            onChange={() => changeScope('session')}
          />
          This session
        </label>
      </fieldset>

      {decision === null ? (
        <div className="agent-gate__actions">
          <button type="button" className="agent-gate__deny" onClick={() => onDecision('deny', scope)}>
            Deny
          </button>
          <button type="button" className="agent-gate__allow" onClick={() => onDecision('allow', scope)}>
            Allow
          </button>
        </div>
      ) : (
        <div className="agent-gate__decision">
          {decision === 'allow' ? 'Permission allowed' : 'Permission denied'}
        </div>
      )}
    </section>
  );
}
