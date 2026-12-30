import { useEffect, useMemo, useState } from 'react';
import { ArrowUpCircle, Check, Loader2, Plus, RefreshCw, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { GENESIS_LOGO_URL } from '../brandConfig';
import { useGenesisAuthStore } from '../auth/useGenesisAuthStore';
import {
  fetchGenesisSkillDetail,
  GenesisSkillsApiError,
  type GenesisOrgSkillDetail,
  type GenesisOrgSkillItem,
} from './genesisSkillsApi';
import { useGenesisSkillsStore } from './useGenesisSkillsStore';
import './GenesisOrgSkillsSection.css';

interface GenesisOrgSkillsSectionProps {
  searchKeyword?: string;
  marketplaceCategory?: string;
  onInstalled?: () => void;
  onNotify?: (type: 'success' | 'error', text: string) => void;
}

const ORG_SKILL_CATEGORY_CODE_MAP: Record<string, string> = {
  'office-productivity': 'office-productivity',
  '办公效率': 'office-productivity',
  '办公与协作': 'office-productivity',
  'software-development': 'software-development',
  '软件开发': 'software-development',
  '编程开发': 'software-development',
  '开发与项目': 'software-development',
  'compliance-legal': 'compliance-legal',
  '合规与法律': 'compliance-legal',
  'finance-wealth': 'finance-wealth',
  '金融与理财': 'finance-wealth',
  '金融财务': 'finance-wealth',
  'content-creation': 'content-creation',
  '内容创作': 'content-creation',
  'multimodal-media': 'multimodal-media',
  '多模态媒体': 'multimodal-media',
  '产品与设计': 'multimodal-media',
  'data-science-research': 'data-science-research',
  '数据与科研': 'data-science-research',
  '数据分析': 'data-science-research',
  '知识研究': 'data-science-research',
  'lifestyle-health': 'lifestyle-health',
  '生活与健康': 'lifestyle-health',
  '生活服务': 'lifestyle-health',
  'business-operations': 'business-operations',
  '商业运营': 'business-operations',
  'education-training': 'education-training',
  '教育教学': 'education-training',
};

const ORG_SKILL_CATEGORY_LABELS: Record<string, string> = {
  'office-productivity': '办公效率',
  'software-development': '软件开发',
  'compliance-legal': '合规与法律',
  'finance-wealth': '金融与理财',
  'content-creation': '内容创作',
  'multimodal-media': '多模态媒体',
  'data-science-research': '数据与科研',
  'lifestyle-health': '生活与健康',
  'business-operations': '商业运营',
  'education-training': '教育教学',
};

function normalizeOrgSkillCategoryCode(raw?: string | null): string {
  const cleaned = (raw ?? '').trim().toLowerCase();
  if (!cleaned) return '';
  return ORG_SKILL_CATEGORY_CODE_MAP[cleaned] ?? '';
}

function formatOrgSkillCategoryLabel(raw?: string | null): string {
  const code = normalizeOrgSkillCategoryCode(raw);
  if (code) return ORG_SKILL_CATEGORY_LABELS[code] ?? code;
  const cleaned = (raw ?? '').trim();
  if (!cleaned || cleaned === 'other' || cleaned === '其他') return '';
  return cleaned;
}

function unsupportedHint(reason?: string | null): string {
  if (reason === 'SCRIPTS_NOT_SUPPORTED') {
    return '含脚本技能暂仅支持云端运行，桌面端暂不可安装';
  }
  if (reason === 'INVALID_PORTABLE_NAME') {
    return '技能标识不符合桌面端规范，暂不可安装';
  }
  return '该版本暂不支持安装到桌面端';
}

export function GenesisOrgSkillsSection({
  searchKeyword = '',
  marketplaceCategory = 'all',
  onInstalled,
  onNotify,
}: GenesisOrgSkillsSectionProps) {
  const { t } = useTranslation();
  const authenticated = useGenesisAuthStore((s) => s.authenticated);
  const openLoginDialog = useGenesisAuthStore((s) => s.openLoginDialog);
  const startLogin = useGenesisAuthStore((s) => s.startLogin);

  const {
    initialized,
    loading,
    installingKey,
    distributionEnabled,
    orgName,
    items,
    error,
    fetchCatalog,
    installSkill,
  } = useGenesisSkillsStore();

  const [expanded, setExpanded] = useState(false);
  const [previewResourceId, setPreviewResourceId] = useState<string | null>(null);
  const [previewDetail, setPreviewDetail] = useState<GenesisOrgSkillDetail | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);

  const previewItem = useMemo(
    () => (previewResourceId ? items.find((i) => i.resource_id === previewResourceId) ?? null : null),
    [items, previewResourceId],
  );

  useEffect(() => {
    if (!authenticated) return;
    if (!initialized && !loading) {
      void fetchCatalog();
    }
  }, [authenticated, initialized, loading, fetchCatalog]);

  useEffect(() => {
    if (!previewResourceId) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setPreviewResourceId(null);
        setPreviewDetail(null);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [previewResourceId]);

  const filteredItems = useMemo(() => {
    const kw = searchKeyword.trim().toLowerCase();
    const cat = marketplaceCategory.trim().toLowerCase();
    return items.filter((item) => {
      if (!kw && cat && cat !== 'all') {
        const itemCode = normalizeOrgSkillCategoryCode(item.category);
        if (itemCode !== cat) return false;
      }
      if (!kw) return true;
      return (
        item.name.toLowerCase().includes(kw) ||
        item.catalog_key.toLowerCase().includes(kw) ||
        item.description.toLowerCase().includes(kw) ||
        item.tags.some((tag) => tag.toLowerCase().includes(kw))
      );
    });
  }, [items, searchKeyword, marketplaceCategory]);

  if (!authenticated) {
    return null;
  }
  if (!searchKeyword.trim() && marketplaceCategory && marketplaceCategory !== 'all' && initialized && !loading && !error && filteredItems.length === 0) {
    return null;
  }

  const visibleItems = expanded || searchKeyword.trim() ? filteredItems : filteredItems.slice(0, 6);

  const handleInstall = async (item: GenesisOrgSkillItem) => {
    if (!item.installable || item.local_status === 'installed' || item.local_status === 'unsupported') {
      return;
    }
    try {
      const res = await installSkill(item.resource_id, item.version_id);
      const verb = res.action === 'upgraded' ? '已升级' : res.action === 'reused' ? '已复用现有版本' : '已安装';
      onNotify?.('success', `${verb}组织技能「${item.name}」（v${item.version_label}）`);
      onInstalled?.();
    } catch (err) {
      if (err instanceof GenesisSkillsApiError) {
        const msg = err.info.hint ? `${err.info.message}（${err.info.hint}）` : err.info.message;
        onNotify?.('error', msg);
      } else {
        onNotify?.('error', '安装组织技能失败，请稍后重试');
      }
    }
  };

  const handleOpenPreview = async (item: GenesisOrgSkillItem) => {
    setPreviewResourceId(item.resource_id);
    setPreviewDetail(null);
    setPreviewLoading(true);
    try {
      const detail = await fetchGenesisSkillDetail(item.resource_id);
      setPreviewDetail(detail);
    } catch {
      setPreviewDetail(null);
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleReLogin = () => {
    openLoginDialog('login');
    void startLogin();
  };

  const renderActionBtn = (item: GenesisOrgSkillItem) => {
    const busy = installingKey === `${item.resource_id}:${item.version_id}`;
    if (!item.installable || item.local_status === 'unsupported') {
      return (
        <button type="button" className="genesis-org-skills__action-btn" disabled>
          仅支持云端
        </button>
      );
    }
    if (item.local_status === 'installed') {
      return (
        <button type="button" className="genesis-org-skills__action-btn" disabled>
          <Check size={14} aria-hidden="true" />
          已安装
        </button>
      );
    }
    if (item.local_status === 'conflict' || item.local_status === 'conflict_foreign_org') {
      return (
        <button type="button" className="genesis-org-skills__action-btn" disabled>
          同名冲突
        </button>
      );
    }
    if (item.local_status === 'update_available') {
      return (
        <button
          type="button"
          className="genesis-org-skills__action-btn genesis-org-skills__action-btn--upgrade"
          disabled={busy || Boolean(installingKey)}
          onClick={(e) => {
            e.stopPropagation();
            void handleInstall(item);
          }}
        >
          {busy ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : <ArrowUpCircle size={14} aria-hidden="true" />}
          升级
        </button>
      );
    }
    return (
      <button
        type="button"
        className="genesis-org-skills__action-btn"
        aria-label={`安装 ${item.name}`}
        disabled={busy || Boolean(installingKey)}
        onClick={(e) => {
          e.stopPropagation();
          void handleInstall(item);
        }}
      >
        {busy ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : <Plus size={15} aria-hidden="true" />}
      </button>
    );
  };

  return (
    <section className="genesis-org-skills" data-testid="genesis-org-skills-section" aria-label="启元AI 组织技能">
      <div className="genesis-org-skills__header">
        <div className="genesis-org-skills__title-group">
          <img
            src={GENESIS_LOGO_URL}
            alt=""
            className="genesis-org-skills__brand-icon"
            aria-hidden="true"
          />
          <span className="genesis-org-skills__title">启元AI 组织技能</span>
          {orgName ? <span className="genesis-org-skills__org-pill">{orgName}</span> : null}
        </div>
        <div className="genesis-org-skills__actions">
          <button
            type="button"
            className="genesis-org-skills__link-btn"
            disabled={loading}
            onClick={() => void fetchCatalog({ forceRefresh: true })}
          >
            <RefreshCw size={13} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
            刷新
          </button>
          {filteredItems.length > 6 && !searchKeyword.trim() ? (
            <button
              type="button"
              className="genesis-org-skills__link-btn"
              onClick={() => setExpanded((prev) => !prev)}
            >
              {expanded ? '收起' : `查看全部 (${filteredItems.length})`}
            </button>
          ) : null}
        </div>
      </div>

      {loading && !initialized ? (
        <div className="genesis-org-skills__banner" role="status">
          <span className="inline-flex items-center gap-2">
            <Loader2 size={15} className="animate-spin" aria-hidden="true" />
            正在同步组织技能目录…
          </span>
        </div>
      ) : error?.code === 'SKILL_SCOPE_MISSING' ? (
        <div className="genesis-org-skills__banner genesis-org-skills__banner--warn" role="alert">
          <div className="genesis-org-skills__banner-body">
            <span className="genesis-org-skills__banner-title">当前登录会话尚未开通企业技能权限</span>
            <span className="genesis-org-skills__banner-hint">
              {error.hint || '请重新登录启元 AI，以获取组织技能目录与安装权限。'}
            </span>
          </div>
          <button type="button" className="genesis-org-skills__primary-btn" onClick={handleReLogin}>
            重新登录开通
          </button>
        </div>
      ) : error ? (
        <div className="genesis-org-skills__banner genesis-org-skills__banner--warn" role="alert">
          <div className="genesis-org-skills__banner-body">
            <span className="genesis-org-skills__banner-title">{error.message}</span>
            {error.hint ? <span className="genesis-org-skills__banner-hint">{error.hint}</span> : null}
          </div>
          <button
            type="button"
            className="genesis-org-skills__primary-btn"
            onClick={() => void fetchCatalog({ forceRefresh: true })}
          >
            重试
          </button>
        </div>
      ) : !distributionEnabled ? (
        <div className="genesis-org-skills__banner">
          <span className="genesis-org-skills__banner-hint">组织管理员已关闭桌面端技能分发策略。</span>
        </div>
      ) : visibleItems.length === 0 ? (
        <div className="genesis-org-skills__banner">
          <span className="genesis-org-skills__banner-hint" data-testid="genesis-org-skills-empty-hint">
            {t(searchKeyword.trim() ? 'genesis.skills.noMatches' : 'genesis.skills.empty')}
          </span>
        </div>
      ) : (
        <div className="genesis-org-skills__grid">
          {visibleItems.map((item) => {
            const unsupported = !item.installable || item.local_status === 'unsupported';
            return (
              <div
                key={item.resource_id}
                role="button"
                tabIndex={0}
                className={`genesis-org-skills__card ${unsupported ? 'genesis-org-skills__card--unsupported' : ''}`}
                data-testid={`genesis-org-skill-card-${item.catalog_key}`}
                onClick={() => void handleOpenPreview(item)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    void handleOpenPreview(item);
                  }
                }}
              >
                <div>
                  <div className="genesis-org-skills__card-top">
                    <div className="flex-1 min-w-0">
                      <div className="genesis-org-skills__card-title" title={item.name}>
                        {item.name}
                      </div>
                      <div className="genesis-org-skills__card-meta">
                        <span className="genesis-org-skills__tag genesis-org-skills__tag--org">
                          <img
                            src={GENESIS_LOGO_URL}
                            alt=""
                            className="genesis-org-skills__tag-logo"
                            aria-hidden="true"
                          />
                          启元AI 组织
                        </span>
                        <span className="genesis-org-skills__tag">v{item.version_label}</span>
                        {formatOrgSkillCategoryLabel(item.category) ? (
                          <span className="genesis-org-skills__tag">{formatOrgSkillCategoryLabel(item.category)}</span>
                        ) : null}
                      </div>
                    </div>
                    {renderActionBtn(item)}
                  </div>
                  <p className="genesis-org-skills__desc mt-2">{item.description || '暂无技能简介'}</p>
                </div>

                {unsupported ? (
                  <div className="genesis-org-skills__inline-note">{unsupportedHint(item.unsupported_reason)}</div>
                ) : item.local_status === 'conflict_foreign_org' ? (
                  <div className="genesis-org-skills__inline-note">
                    与已安装的其他组织（{item.conflict_org_name || '未知组织'}）同名技能冲突，请先在「我的技能」中卸载
                  </div>
                ) : item.local_status === 'conflict' ? (
                  <div className="genesis-org-skills__inline-note">
                    与本地已有同名技能「{item.catalog_key}」冲突，不会覆盖您的个人技能
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      )}

      {previewItem ? (
        <div
          className="genesis-org-skills__modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label={previewItem.name}
          onClick={() => {
            setPreviewResourceId(null);
            setPreviewDetail(null);
          }}
        >
          <div className="genesis-org-skills__modal" onClick={(e) => e.stopPropagation()}>
            <div className="genesis-org-skills__modal-header">
              <div>
                <div className="genesis-org-skills__card-title">{previewItem.name}</div>
                <div className="genesis-org-skills__card-meta">
                  <span className="genesis-org-skills__tag genesis-org-skills__tag--org">
                    <img
                      src={GENESIS_LOGO_URL}
                      alt=""
                      className="genesis-org-skills__tag-logo"
                      aria-hidden="true"
                    />
                    启元AI{orgName ? ` · ${orgName}` : ' 组织'}
                  </span>
                  <span className="genesis-org-skills__tag">{previewItem.catalog_key}</span>
                  <span className="genesis-org-skills__tag">v{previewItem.version_label}</span>
                  <span className="genesis-org-skills__tag">只读托管</span>
                </div>
              </div>
              <button
                type="button"
                className="genesis-org-skills__link-btn"
                aria-label="关闭预览"
                onClick={() => {
                  setPreviewResourceId(null);
                  setPreviewDetail(null);
                }}
              >
                <X size={16} aria-hidden="true" />
              </button>
            </div>
            <div className="genesis-org-skills__modal-body">
              <p>{previewItem.description || '暂无描述'}</p>
              {!previewItem.installable ? (
                <div className="genesis-org-skills__inline-note mt-2">
                  {unsupportedHint(previewItem.unsupported_reason)}
                </div>
              ) : null}
              {previewLoading ? (
                <div className="mt-4 inline-flex items-center gap-2 text-text-muted">
                  <Loader2 size={14} className="animate-spin" aria-hidden="true" />
                  正在加载技能说明…
                </div>
              ) : previewDetail?.readme_markdown ? (
                <pre className="genesis-org-skills__modal-pre">{previewDetail.readme_markdown}</pre>
              ) : null}
            </div>
            <div className="genesis-org-skills__modal-footer">
              <button
                type="button"
                className="genesis-org-skills__link-btn"
                onClick={() => {
                  setPreviewResourceId(null);
                  setPreviewDetail(null);
                }}
              >
                关闭
              </button>
              {renderActionBtn(previewItem)}
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}
