import { catalogAwaitingItems, type CatalogCacheMetadata } from '../../features/catalogCache';
import { useMemo, useState, type ReactNode } from 'react';
/**
 * 技能广场视图（默认列表 / 「更多」专页）
 *
 * 广场技能详情页由 SkillDetailView（mode 'hub'）渲染。
 */
import { useTranslation } from 'react-i18next';
import { ChevronRight, Loader2 } from 'lucide-react';
import BackIcon from '../../assets/work-mode/arrow-left.svg?react';
import { CategoryTabs, EmptyState, LoadingSpinner, type PageCardActionProps } from '../ui';
import { AssetOriginFilter } from '../../genesis/marketplace/AssetOriginFilter';
import {
  countItemsByOrigin,
  matchesOriginFilter,
  type AssetOriginFilterValue,
} from '../../genesis/marketplace/assetProvenance';
import { MARKETPLACE_CATEGORIES, hubMarketplaceItemKey } from './skillPanelUtils';
import { HubSkillCard } from './SkillPanelWidgets';
import type { MarketplaceSubView } from './useHubMarketplace';
import type { MarketplacePluginItem } from './types';

interface MarketplaceViewProps {
  marketplaceSubView: MarketplaceSubView;
  teamSkills: MarketplacePluginItem[];
  featuredSkills: MarketplacePluginItem[];
  hubTeamMore: MarketplacePluginItem[];
  hubSkillMore: MarketplacePluginItem[];
  hubSkills: MarketplacePluginItem[];
  hubLoading: boolean;
  hubCache?: CatalogCacheMetadata;
  hubMoreLoading: boolean;
  searchKeyword: string;
  marketplaceCategory: (typeof MARKETPLACE_CATEGORIES)[number];
  onSelectHubSkill: (skill: MarketplacePluginItem) => void;
  renderHubSkillAction: (skill: MarketplacePluginItem) => PageCardActionProps;
  onCategoryChange: (nextCategory: (typeof MARKETPLACE_CATEGORIES)[number]) => void;
  onOpenMore: (kind: 'swarmskill' | 'skill') => void;
  onOpenPacks: () => void;
  onBackFromMore: () => void;
  /** Genesis Platform 组织技能置顶插槽（已登录时展示） */
  orgSkillsSlot?: ReactNode;
}

export function MarketplaceView({
  marketplaceSubView,
  teamSkills,
  featuredSkills,
  hubTeamMore,
  hubSkillMore,
  hubSkills,
  hubLoading,
  hubCache,
  hubMoreLoading,
  searchKeyword,
  marketplaceCategory,
  onSelectHubSkill,
  renderHubSkillAction,
  onCategoryChange,
  onOpenMore,
  onOpenPacks,
  onBackFromMore,
  orgSkillsSlot,
}: MarketplaceViewProps) {
  const { t } = useTranslation();
  const [originFilter, setOriginFilter] = useState<AssetOriginFilterValue>('all');

  const skillPacks = useMemo(
    () => featuredSkills.filter((skill) => skill.skill_type === 'skillpack' || skill.plugin_type === 'skillpack'),
    [featuredSkills],
  );
  const packPage = marketplaceSubView === 'packs';
  const rawMoreItems = packPage ? skillPacks : marketplaceSubView === 'team' ? hubTeamMore : hubSkillMore;
  const moreOriginCounts = useMemo(() => countItemsByOrigin(rawMoreItems), [rawMoreItems]);
  const moreItems = useMemo(
    () => rawMoreItems.filter((skill) => matchesOriginFilter(skill, originFilter)),
    [rawMoreItems, originFilter],
  );

  const activeListItems = useMemo(
    () => (searchKeyword ? hubSkills : [...teamSkills, ...featuredSkills]),
    [searchKeyword, hubSkills, teamSkills, featuredSkills],
  );
  const originCounts = useMemo(() => countItemsByOrigin(activeListItems), [activeListItems]);
  const filteredHubSkills = useMemo(
    () => hubSkills.filter((skill) => matchesOriginFilter(skill, originFilter)),
    [hubSkills, originFilter],
  );
  const filteredTeamSkills = useMemo(
    () => teamSkills.filter((skill) => matchesOriginFilter(skill, originFilter)),
    [teamSkills, originFilter],
  );
  const filteredFeaturedSkills = useMemo(
    () => featuredSkills.filter((skill) => matchesOriginFilter(skill, originFilter)),
    [featuredSkills, originFilter],
  );

  if (!searchKeyword && (packPage || marketplaceSubView === 'team' || marketplaceSubView === 'skill')) {
    return (
      <div
        data-testid={
          packPage ? 'skill-panel-all-packs-page' : marketplaceSubView === 'team' ? 'skill-panel-team-skills-page' : 'skill-panel-featured-skills-page'
        }
        className="mt-4 flex-1 flex flex-col min-h-0"
      >
        <div className="page-shell flex items-center justify-between mb-3">
          <span
            data-testid={
              marketplaceSubView === 'team'
                ? 'skill-panel-team-skills-title'
                : 'skill-panel-featured-skills-more-title'
            }
            className="font-bold text-text-strong"
            style={{ fontSize: '16px' }}
          >
            {packPage ? t('skills.allSkillPacks') : marketplaceSubView === 'team' ? t('skills.featuredTeamSkills') : t('skills.featuredSkills')}
          </span>
          <button
            type="button"
            onClick={onBackFromMore}
            className="flex items-center gap-0.5 text-sm text-text"
            data-testid={
              marketplaceSubView === 'team'
                ? 'skill-panel-team-skills-back-btn'
                : 'skill-panel-featured-skills-back-btn'
            }
          >
            <BackIcon aria-hidden="true" />
            {t('agentManagement.actions.back')}
          </button>
        </div>
        <div className="page-shell mb-3">
          <AssetOriginFilter
            value={originFilter}
            onChange={setOriginFilter}
            counts={moreOriginCounts}
            testId="skill-panel-more-origin-filter"
          />
        </div>
        <div className="page-scroll flex-1 min-h-0 overflow-y-auto">
          {hubMoreLoading || catalogAwaitingItems(rawMoreItems.length, hubCache) ? (
            <div
              className="flex flex-1 min-h-[200px] items-center justify-center"
              role="status"
              aria-label={t('common.loading')}
              data-testid="skill-panel-hub-more-loading"
            >
              <Loader2 size={28} className="animate-spin text-text-muted" aria-hidden="true" />
            </div>
          ) : moreItems.length === 0 ? (
            <EmptyState id="skill-panel-hub-more-empty" className="flex-1 min-h-[200px]" text={t('skills.noMatches')} />
          ) : (
            <div className="card-grid-auto">
              {moreItems.map((skill) => (
                <HubSkillCard
                  key={skill.asset_id}
                  skill={skill}
                  onSelect={() => onSelectHubSkill(skill)}
                  action={renderHubSkillAction(skill)}
                />
              ))}
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-1 flex-col min-h-0">
      <div className="page-shell flex flex-col gap-2">
        {!searchKeyword ? (
          <CategoryTabs
            items={MARKETPLACE_CATEGORIES.map((cat) => ({
              value: cat,
              label: t(`skills.marketplaceCategories.${cat}`),
            }))}
            value={marketplaceCategory}
            onChange={onCategoryChange}
          />
        ) : null}
        <AssetOriginFilter
          value={originFilter}
          onChange={setOriginFilter}
          counts={originCounts}
          className="mb-1"
          testId="skill-panel-origin-filter"
        />
      </div>

      {hubLoading ||
      catalogAwaitingItems(
        searchKeyword ? hubSkills.length : teamSkills.length + featuredSkills.length,
        hubCache,
      ) ? (
        <div
          className="flex flex-1 min-h-0 items-center justify-center"
          role="status"
          aria-label={t('common.loading')}
          data-testid="skill-panel-hub-list-loading"
        >
          <LoadingSpinner size={28} />
        </div>
      ) : searchKeyword ? (
        <div className="page-scroll flex-1 min-h-0 overflow-y-auto">
          {orgSkillsSlot}
          {filteredHubSkills.length === 0 ? (
            <EmptyState id="skill-panel-hub-list-empty" className="page-shell mt-4" text={t('skills.noMatches')} />
          ) : (
            <div className="card-grid-auto">
              {filteredHubSkills.map((skill) => (
                <HubSkillCard
                  key={hubMarketplaceItemKey(skill)}
                  skill={skill}
                  onSelect={() => onSelectHubSkill(skill)}
                  action={renderHubSkillAction(skill)}
                />
              ))}
            </div>
          )}
        </div>
      ) : filteredTeamSkills.length === 0 && filteredFeaturedSkills.length === 0 && !orgSkillsSlot ? (
        <EmptyState id="skill-panel-hub-list-empty" className="page-shell mt-4" text={t('skills.noMatches')} />
      ) : (
        <div className="page-scroll flex-1 min-h-0 overflow-y-auto">
          {orgSkillsSlot}
          {filteredTeamSkills.length > 0 && (
            <>
              <div className="flex items-center justify-between mb-3">
                <span
                  data-testid="skill-panel-featured-skills-title"
                  className="font-bold text-text-strong"
                  style={{ fontSize: '16px' }}
                >
                  {t('skills.featuredTeamSkills')}
                </span>
                <button
                  type="button"
                  onClick={() => onOpenMore('swarmskill')}
                  className="flex items-center gap-0.5 text-sm text-text"
                  data-testid="skill-panel-team-skills-more-btn"
                >
                  {t('nav.more')}
                  <ChevronRight size={16} aria-hidden="true" />
                </button>
              </div>
              <div className="card-grid-auto mb-6">
                {filteredTeamSkills.map((skill) => (
                  <HubSkillCard
                    key={skill.asset_id}
                    skill={skill}
                    onSelect={() => onSelectHubSkill(skill)}
                    action={renderHubSkillAction(skill)}
                  />
                ))}
              </div>
            </>
          )}

          {filteredFeaturedSkills.length > 0 && (
            <>
              <div className="flex items-center justify-between mb-3">
                <span className="font-bold text-text-strong" style={{ fontSize: '16px' }}>
                  {t('skills.featuredSkills')}
                </span>
                {skillPacks.length > 3 && (
                  <button type="button" onClick={onOpenPacks} className="ml-auto mr-3 text-sm text-text" data-testid="skill-panel-all-packs-btn">
                    {t('skills.allSkillPacks')}
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => onOpenMore('skill')}
                  className="flex items-center gap-0.5 text-sm text-text"
                  data-testid="skill-panel-featured-skills-more-btn"
                >
                  {t('nav.more')}
                  <ChevronRight size={16} aria-hidden="true" />
                </button>
              </div>
              <div className="card-grid-auto">
                {filteredFeaturedSkills.map((skill) => (
                  <HubSkillCard
                    key={skill.asset_id}
                    skill={skill}
                    onSelect={() => onSelectHubSkill(skill)}
                    action={renderHubSkillAction(skill)}
                  />
                ))}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
