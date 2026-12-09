import { FileIcon, resolveFileIconType, type FileIconType } from '../../components/FileIcon';
import { buildRawFileUrl, type LibrarySource } from './libraryApi';

interface FileTypeBadgeProps {
  fileType: string;
  isDir?: boolean;
  size?: 'sm' | 'md' | 'lg';
  source?: LibrarySource;
  path?: string;
  showThumbnail?: boolean;
  name?: string;
}

const FILE_TYPE_FALLBACK: Record<string, FileIconType> = {
  folder: 'folder',
  markdown: 'md',
  md: 'md',
  text: 'document',
  document: 'document',
  docx: 'word',
  word: 'word',
  spreadsheet: 'xls',
  xls: 'xls',
  presentation: 'ppt',
  ppt: 'ppt',
  pdf: 'pdf',
  html: 'html',
  image: 'image',
  video: 'video',
  audio: 'audio',
  code: 'code',
  python: 'python',
  archive: 'archive',
  other: 'unknown',
};

const ICON_SIZES: Record<'sm' | 'md' | 'lg', number> = {
  sm: 22,
  md: 28,
  lg: 46,
};

function resolveLibraryFileIconType(
  fileType: string,
  isDir?: boolean,
  name?: string,
  path?: string,
): FileIconType {
  if (isDir || fileType === 'folder') {
    return 'folder';
  }
  const candidate = name || path;
  if (candidate) {
    const byName = resolveFileIconType(candidate);
    if (byName !== 'unknown') {
      return byName;
    }
  }
  return FILE_TYPE_FALLBACK[fileType] ?? 'unknown';
}

export function FileTypeBadge({
  fileType,
  isDir,
  size = 'md',
  source,
  path,
  showThumbnail = false,
  name,
}: FileTypeBadgeProps) {
  if (!isDir && showThumbnail && fileType === 'image' && source && path) {
    return (
      <span className={`gl-badge gl-badge--${size} gl-badge--thumb`}>
        <img src={buildRawFileUrl(source, path)} alt={name || ''} loading="lazy" />
      </span>
    );
  }

  const iconType = resolveLibraryFileIconType(fileType, isDir, name, path);

  return (
    <span className={`gl-badge gl-badge--${size} gl-badge--file-icon`}>
      <FileIcon iconType={iconType} size={ICON_SIZES[size]} />
    </span>
  );
}
