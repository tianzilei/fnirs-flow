import { useId, type Ref } from 'react';

export function OperatorSignatureField({ purpose, value, onChange, disabled, inputRef }: {
  purpose: 'approval' | 'archive';
  value: string;
  onChange: (value: string) => void;
  disabled: boolean;
  inputRef?: Ref<HTMLInputElement>;
}) {
  const helpId = useId();
  return (
    <div className="operator-signature-field">
      <label>
        <span>Operator Signature</span>
        <input ref={inputRef} type="text" required maxLength={200} placeholder="Type your name"
          autoComplete="off" aria-describedby={helpId}
          value={value} disabled={disabled} onChange={event => onChange(event.target.value)} />
      </label>
      <p id={helpId}>{purpose === 'archive'
        ? 'Your name and the time will be recorded with the local run archive.'
        : 'Your name and the time will be saved with this plan and its recording list.'}</p>
    </div>
  );
}
