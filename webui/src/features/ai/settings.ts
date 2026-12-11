import { create } from 'zustand';
import { persist } from 'zustand/middleware';

export type AISettings =
  | { mode: 'template' }
  | { mode: 'openai-compatible'; provider_id: string; model: string };

interface AISettingsStore {
  settings: AISettings;
  save: (settings: AISettings) => void;
}

export const useAISettings = create<AISettingsStore>()(persist(
  (set) => ({
    settings: { mode: 'template' },
    save: (settings) => set({ settings }),
  }),
  { name: 'fnirs-flow-ai-selection' },
));
