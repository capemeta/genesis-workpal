import { useTranslation } from 'react-i18next';
import {
  catalogCacheNotice,
  catalogCacheTimestamp,
  formatCatalogCacheUpdatedAt,
  type CatalogCacheMetadata,
} from '../../features/catalogCache';

/**
 * 目录缓存状态提示：stale/刷新失败时在当前页面内联展示轻量状态文本，
 * 不弹全局浮动 toast，避免遮挡页面交互或在切页后残留。
 */
export function CatalogCacheNotice({ cache }: { cache?: CatalogCacheMetadata }) {
  const { t, i18n } = useTranslation();
  const notice = catalogCacheNotice(cache);
  if (!notice) return null;

  const text = notice.kind === 'error'
    ? t('marketplace.cache.refreshFailed')
    : t('marketplace.cache.stale');
  const updatedText = formatCatalogCacheUpdatedAt(notice.updatedAt, i18n.language);
  const updatedTimestamp = catalogCacheTimestamp(notice.updatedAt);

  return (
    <p
      className="page-shell flex-none py-1.5 text-xs text-text-muted"
      role="status"
      data-testid="marketplace-cache-notice"
      data-variant={notice.kind}
    >
      {text}
      {updatedText && updatedTimestamp !== null && (
        <time data-testid="marketplace-cache-updated" dateTime={new Date(updatedTimestamp).toISOString()}>
          {' '}
          {t('marketplace.cache.updatedAt', { time: updatedText })}
        </time>
      )}
    </p>
  );
}
