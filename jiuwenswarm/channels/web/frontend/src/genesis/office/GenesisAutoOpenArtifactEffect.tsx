import { useCallback } from 'react';
import { useSessionArtifacts } from '../../components/ArtifactsPanel';
import { openFileInDesktopBrowser } from '../../features/desktopBrowserFile';
import { useAutoOpenArtifact } from './useAutoOpenArtifact';

export interface GenesisAutoOpenArtifactEffectProps {
  sessionId: string;
  mode: string;
  isProcessing: boolean;
  shouldFullscreen: boolean;
  onOpenArtifactPanel: (artifactId: string) => void;
}

/**
 * Keeps automatic artifact preview opening active at the App level even when
 * the collapsed floating overview card is hidden by default and ToolPanel is
 * not mounted.
 */
export function GenesisAutoOpenArtifactEffect({
  sessionId,
  mode,
  isProcessing,
  shouldFullscreen,
  onOpenArtifactPanel,
}: GenesisAutoOpenArtifactEffectProps): null {
  const sessionArtifacts = useSessionArtifacts();

  const handleAutoOpen = useCallback(
    (artifactId: string) => {
      if (mode === 'auto_harness') return;
      const artifact = sessionArtifacts.find((item) => item.id === artifactId);
      if (artifact && openFileInDesktopBrowser({ name: artifact.name, download_url: artifact.downloadUrl })) {
        return;
      }
      onOpenArtifactPanel(artifactId);
    },
    [mode, onOpenArtifactPanel, sessionArtifacts],
  );

  useAutoOpenArtifact({
    sessionId,
    artifacts: sessionArtifacts,
    isProcessing,
    shouldFullscreen,
    onAutoOpen: handleAutoOpen,
  });

  return null;
}
