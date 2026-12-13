import { ShieldCheck } from 'lucide-react';
import { useStore } from '../store';
import { ConfirmButton } from './ConfirmButton';

export function TrustAtomButton({ atomId, showId = false }: { atomId: string; showId?: boolean }) {
  const project = useStore((state) => state.project);
  const loading = useStore((state) => state.loading);
  if (!project) return null;
  return (
    <ConfirmButton key={project.id} className="ghost-button compact" disabled={loading}
      aria-label={`Review trust for ${atomId}`}
      question={`Allow “${atomId}” to run in “${project.name}”?`}
      detail={`This removes the atom from quarantine in project ${project.id} and allows it to run. Continue only if you have reviewed the atom and trust its source.`}
      action="Confirm trust"
      onConfirm={() => {
        const current = useStore.getState();
        if (current.loading || current.project?.id !== project.id) return;
        if (current.importStatus?.quarantined_atoms.includes(atomId) ||
            current.readiness?.quarantined_atoms?.includes(atomId)) void current.trustAtom(atomId);
      }}>
      <ShieldCheck size={14} aria-hidden="true" />
      {showId ? `Review trust for ${atomId}…` : 'Review trust…'}
    </ConfirmButton>
  );
}
