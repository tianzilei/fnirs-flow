import { type ButtonHTMLAttributes, type ReactNode, useId, useRef, useState } from 'react';

type Props = Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'onClick'> & {
  question: string;
  detail: ReactNode;
  action: string;
  onConfirm: () => void;
  extra?: ReactNode;
  skipConfirmation?: boolean;
};

// Keep the native dialog mounted so Escape and Cancel restore the trigger's focus.
export function ConfirmButton({
  question, detail, action, onConfirm, extra, skipConfirmation, children, ...trigger
}: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  const [open, setOpen] = useState(false);
  const close = () => {
    ref.current?.close();
    setOpen(false);
  };

  return (
    <>
      <button {...trigger} type="button" aria-haspopup={skipConfirmation ? undefined : 'dialog'}
        onClick={(event) => {
          if (skipConfirmation) return onConfirm();
          event.currentTarget.focus();
          setOpen(true);
          ref.current?.showModal();
        }}>
        {children}
      </button>
      <dialog ref={ref} className="confirm-dialog" aria-labelledby={id} aria-describedby={`${id}-detail`}
        onCancel={(event) => { event.preventDefault(); close(); }}>
        <h3 id={id}>{question}</h3>
        <p id={`${id}-detail`}>{detail}</p>
        <div className="button-group">
          <button type="button" className="ghost-button" onClick={close}>Cancel</button>
          {extra}
          <button type="button" className="primary-button" disabled={trigger.disabled || !open}
            onClick={() => {
              if (!ref.current?.open) return;
              close();
              onConfirm();
            }}>{action}</button>
        </div>
      </dialog>
    </>
  );
}
