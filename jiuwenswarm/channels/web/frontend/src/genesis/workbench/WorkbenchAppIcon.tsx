import { useEffect, useState } from 'react';
import type { WorkbenchIcon } from './types';
import { resolveWorkbenchIconUrl } from './workbenchApi';

interface WorkbenchAppIconProps {
  icon: WorkbenchIcon;
  fallbackText: string;
  size?: 'xs' | 'sm' | 'md' | 'lg';
}

export function WorkbenchAppIcon({ icon, fallbackText, size = 'md' }: WorkbenchAppIconProps) {
  const [imgFailed, setImgFailed] = useState(false);

  useEffect(() => {
    setImgFailed(false);
  }, [icon.type, icon.value]);

  const shortText = (icon.type === 'text' && icon.value ? icon.value : fallbackText || 'AP').slice(0, 2);

  const imageSrc =
    icon.type === 'image' && icon.value
      ? resolveWorkbenchIconUrl(icon.value)
      : icon.type === 'favicon' && icon.value
        ? icon.value
        : null;

  const showImage = Boolean(imageSrc && !imgFailed);

  return (
    <span
      className={`gwb-app-icon gwb-app-icon--${size}${showImage ? ' gwb-app-icon--image' : ''}`}
      style={{ backgroundColor: showImage ? '#FFFFFF' : icon.color || '#2563EB' }}
      aria-hidden="true"
    >
      {showImage && imageSrc ? (
        <img
          src={imageSrc}
          alt=""
          className="gwb-app-icon__img"
          onError={() => setImgFailed(true)}
          draggable={false}
        />
      ) : icon.type === 'glyph' && icon.value ? (
        <span className="gwb-app-icon__glyph">{icon.value}</span>
      ) : (
        <span className="gwb-app-icon__text">{shortText}</span>
      )}
    </span>
  );
}
