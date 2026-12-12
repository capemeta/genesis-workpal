import { useEffect, useRef, useState } from 'react';
import { Sparkles, Upload, X } from 'lucide-react';
import { toast } from '../../components/ui/Toast/toastStore';
import { WorkbenchAppIcon } from './WorkbenchAppIcon';
import {
  WORKBENCH_ICON_COLORS,
  WORKBENCH_ICON_GLYPHS,
  type WorkbenchApp,
  type WorkbenchIcon,
  type WorkbenchIconType,
  type WorkbenchOpenMode,
} from './types';
import {
  resolveEffectiveAgentId,
  resolveEffectiveIcon,
  resolveEffectiveOpenMode,
  useWorkbenchStore,
} from './useWorkbenchStore';
import { inspectWorkbenchUrl, uploadWorkbenchIcon } from './workbenchApi';

interface WorkbenchAppModalProps {
  initialPage?: { name: string; url: string };
  open: boolean;
  editingApp: WorkbenchApp | null;
  onClose: () => void;
}

const DEFAULT_GROUPS = ['个人常用', '办公协同', '研发效能', '数据看板', '设计创意'];

export function WorkbenchAppModal({ open, editingApp, onClose, initialPage }: WorkbenchAppModalProps) {
  const preferences = useWorkbenchStore((s) => s.preferences);
  const maxDockItems = useWorkbenchStore((s) => s.maxDockItems);
  const agents = useWorkbenchStore((s) => s.agents);
  const loadAgents = useWorkbenchStore((s) => s.loadAgents);
  const createPersonalApp = useWorkbenchStore((s) => s.createPersonalApp);
  const updatePersonalApp = useWorkbenchStore((s) => s.updatePersonalApp);
  const updateOrgAppOverride = useWorkbenchStore((s) => s.updateOrgAppOverride);
  const pushOverlay = useWorkbenchStore((s) => s.pushOverlay);
  const popOverlay = useWorkbenchStore((s) => s.popOverlay);

  const isOrgApp = editingApp?.source === 'org';

  const [url, setUrl] = useState('');
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [group, setGroup] = useState('个人常用');
  const [openMode, setOpenMode] = useState<WorkbenchOpenMode>('embedded');
  const [defaultAgentId, setDefaultAgentId] = useState<string>('');
  const [iconType, setIconType] = useState<WorkbenchIconType>('text');
  const [iconValue, setIconValue] = useState('');
  const [iconColor, setIconColor] = useState<string>(WORKBENCH_ICON_COLORS[0]);
  const [addToFavorites, setAddToFavorites] = useState(true);
  const [pinToDock, setPinToDock] = useState(false);

  const [inspecting, setInspecting] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [saving, setSaving] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    void pushOverlay();
    return () => {
      popOverlay();
    };
  }, [open, pushOverlay, popOverlay]);

  useEffect(() => {
    if (!open) return;
    void loadAgents();
    if (editingApp) {
      const effectiveIcon = resolveEffectiveIcon(editingApp, preferences);
      setUrl(editingApp.url);
      setName(editingApp.name);
      setDescription(editingApp.description || '');
      setGroup(editingApp.group || '个人常用');
      setOpenMode(resolveEffectiveOpenMode(editingApp, preferences));
      setDefaultAgentId(resolveEffectiveAgentId(editingApp, preferences) || '');
      setIconType(effectiveIcon.type);
      setIconValue(effectiveIcon.value);
      setIconColor(effectiveIcon.color || WORKBENCH_ICON_COLORS[0]);
      setAddToFavorites(preferences.favorite_ids.includes(editingApp.app_id));
      setPinToDock(preferences.dock_ids.includes(editingApp.app_id));
    } else {
      setUrl(initialPage?.url ?? '');
      setName(initialPage?.name ?? '');
      setDescription('');
      setGroup('个人常用');
      setOpenMode('embedded');
      setDefaultAgentId('');
      setIconType('text');
      setIconValue('');
      setIconColor(WORKBENCH_ICON_COLORS[0]);
      setAddToFavorites(true);
      setPinToDock(false);
    }
  }, [open, editingApp, initialPage, preferences, loadAgents]);

  if (!open) return null;

  const previewIcon: WorkbenchIcon = {
    type: iconType,
    value:
      iconType === 'text'
        ? (iconValue || name.trim().slice(0, 2) || 'AP')
        : iconType === 'glyph'
          ? (iconValue || '🌐')
          : iconValue,
    color: iconColor,
  };

  const handleInspectUrl = async () => {
    const trimmed = url.trim();
    if (!trimmed) {
      toast.open({ content: '请先输入或粘贴网址', variant: 'warning' });
      return;
    }
    setInspecting(true);
    try {
      const res = await inspectWorkbenchUrl(trimmed);
      setUrl(res.url);
      if (!name.trim()) {
        setName(res.title);
      }
      if (res.favicon_url) {
        setIconType('favicon');
        setIconValue(res.favicon_url);
      } else if (iconType === 'text') {
        setIconValue(res.short_name);
      }
      toast.open({
        content: res.reachable ? `已自动识别站点：${res.title}` : '已完成网址格式校验，请按需补充标题与图标',
        variant: 'success',
      });
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '自动识别失败，可手动填写名称与图标',
        variant: 'error',
      });
    } finally {
      setInspecting(false);
    }
  };

  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    if (file.size > 256 * 1024) {
      toast.open({ content: '自定义图标文件不能超过 256KB', variant: 'warning' });
      return;
    }
    setUploading(true);
    try {
      const base64 = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ''));
        reader.onerror = () => reject(new Error('读取图片失败'));
        reader.readAsDataURL(file);
      });
      const uploaded = await uploadWorkbenchIcon(base64, file.type || 'image/png');
      setIconType('image');
      setIconValue(uploaded.filename);
      toast.open({ content: '自定义图标已上传', variant: 'success' });
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '上传自定义图标失败',
        variant: 'error',
      });
    } finally {
      setUploading(false);
    }
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    try {
      if (editingApp && isOrgApp) {
        const ok = await updateOrgAppOverride(editingApp.app_id, {
          open_mode: editingApp.allow_user_open_mode_override ? openMode : null,
          default_agent_id: defaultAgentId || null,
          custom_icon: previewIcon,
        });
        if (ok) onClose();
        return;
      }

      const trimmedUrl = url.trim();
      const trimmedName = name.trim();
      if (!trimmedUrl || !trimmedName) {
        toast.open({ content: '请填写应用网址与名称', variant: 'warning' });
        return;
      }

      if (editingApp) {
        const updated = await updatePersonalApp(editingApp.app_id, {
          name: trimmedName,
          short_name: trimmedName.slice(0, 2),
          description: description.trim(),
          url: trimmedUrl,
          group: group.trim() || '个人常用',
          open_mode: openMode,
          default_agent_id: defaultAgentId || null,
          icon: previewIcon,
        });
        if (updated) onClose();
      } else {
        const created = await createPersonalApp({
          name: trimmedName,
          short_name: trimmedName.slice(0, 2),
          description: description.trim(),
          url: trimmedUrl,
          group: group.trim() || '个人常用',
          open_mode: openMode,
          default_agent_id: defaultAgentId || null,
          icon: previewIcon,
          add_to_favorites: addToFavorites,
          pin_to_dock: pinToDock,
        });
        if (created) onClose();
      }
    } finally {
      setSaving(false);
    }
  };

  const dockFull = !editingApp && preferences.dock_ids.length >= maxDockItems;

  return (
    <div
      className="gwb-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={editingApp ? '编辑应用中心应用' : '添加个人应用'}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <form className="gwb-modal" onSubmit={handleSubmit}>
        <div className="gwb-modal__head">
          <h3 className="gwb-modal__title">
            {editingApp
              ? isOrgApp
                ? `个性化配置「${editingApp.name}」`
                : `编辑「${editingApp.name}」`
              : '添加个人常用应用'}
          </h3>
          <button type="button" className="gwb-icon-btn" onClick={onClose} aria-label="关闭">
            <X size={16} />
          </button>
        </div>

        <div className="gwb-modal__body">
          {/* Custom icon configurator */}
          <div className="gwb-icon-studio">
            <WorkbenchAppIcon icon={previewIcon} fallbackText={name || 'AP'} size="lg" />
            <div className="gwb-icon-studio__controls">
              <div className="gwb-field-label">自定义应用图标</div>
              <div className="gwb-icon-mode-row">
                <button
                  type="button"
                  className={`gwb-pill-btn${iconType === 'text' ? ' gwb-pill-btn--active' : ''}`}
                  onClick={() => {
                    setIconType('text');
                    setIconValue(name.trim().slice(0, 2) || 'AP');
                  }}
                >
                  文字徽标
                </button>
                <button
                  type="button"
                  className={`gwb-pill-btn${iconType === 'glyph' ? ' gwb-pill-btn--active' : ''}`}
                  onClick={() => {
                    setIconType('glyph');
                    if (!WORKBENCH_ICON_GLYPHS.includes(iconValue as (typeof WORKBENCH_ICON_GLYPHS)[number])) {
                      setIconValue(WORKBENCH_ICON_GLYPHS[0]);
                    }
                  }}
                >
                  精选图标库
                </button>
                <button
                  type="button"
                  className={`gwb-pill-btn${iconType === 'image' ? ' gwb-pill-btn--active' : ''}`}
                  disabled={uploading}
                  onClick={() => fileInputRef.current?.click()}
                >
                  <Upload size={12} />
                  {uploading ? '上传中…' : '上传图片/SVG'}
                </button>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept="image/png,image/jpeg,image/webp,image/gif,image/x-icon,image/svg+xml"
                  style={{ display: 'none' }}
                  onChange={handleFileChange}
                />
              </div>
            </div>
          </div>

          {iconType === 'glyph' ? (
            <div className="gwb-glyph-grid">
              {WORKBENCH_ICON_GLYPHS.map((glyph) => (
                <button
                  key={glyph}
                  type="button"
                  className={`gwb-glyph-opt${iconValue === glyph ? ' gwb-glyph-opt--active' : ''}`}
                  onClick={() => setIconValue(glyph)}
                >
                  {glyph}
                </button>
              ))}
            </div>
          ) : null}

          <div>
            <div className="gwb-field-label">图标底色</div>
            <div className="gwb-swatch-row">
              {WORKBENCH_ICON_COLORS.map((color) => (
                <button
                  key={color}
                  type="button"
                  className={`gwb-swatch${iconColor.toUpperCase() === color.toUpperCase() ? ' gwb-swatch--active' : ''}`}
                  style={{ backgroundColor: color }}
                  aria-label={`选择颜色 ${color}`}
                  onClick={() => setIconColor(color)}
                />
              ))}
            </div>
          </div>

          {!isOrgApp ? (
            <>
              <div>
                <label className="gwb-field-label" htmlFor="gwb-url-input">
                  应用网址（URL）
                </label>
                <div className="gwb-input-inline">
                  <input
                    id="gwb-url-input"
                    className="gwb-input"
                    value={url}
                    onChange={(e) => setUrl(e.target.value)}
                    placeholder="粘贴链接，例如 https://oa.company.com"
                    required
                  />
                  <button
                    type="button"
                    className="gwb-btn-secondary"
                    disabled={inspecting}
                    onClick={() => void handleInspectUrl()}
                  >
                    <Sparkles size={13} />
                    {inspecting ? '识别中…' : '自动识别'}
                  </button>
                </div>
              </div>

              <div className="gwb-form-grid">
                <div>
                  <label className="gwb-field-label" htmlFor="gwb-name-input">
                    应用名称
                  </label>
                  <input
                    id="gwb-name-input"
                    className="gwb-input"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="例如：OA 办公审批"
                    maxLength={64}
                    required
                  />
                </div>
                <div>
                  <label className="gwb-field-label" htmlFor="gwb-group-input">
                    分组标签
                  </label>
                  <input
                    id="gwb-group-input"
                    className="gwb-input"
                    list="gwb-group-suggestions"
                    value={group}
                    onChange={(e) => setGroup(e.target.value)}
                    maxLength={32}
                  />
                  <datalist id="gwb-group-suggestions">
                    {DEFAULT_GROUPS.map((item) => (
                      <option key={item} value={item} />
                    ))}
                  </datalist>
                </div>
              </div>

              <div>
                <label className="gwb-field-label" htmlFor="gwb-desc-input">
                  简介说明（选填）
                </label>
                <input
                  id="gwb-desc-input"
                  className="gwb-input"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="一句话说明该系统的用途"
                  maxLength={240}
                />
              </div>
            </>
          ) : (
            <div className="gwb-org-readonly-tip">
              企业公共应用的地址与名称由启元平台统一维护；您可在此自定义图标与个人打开偏好。
            </div>
          )}

          <div>
            <label className="gwb-field-label" htmlFor="gwb-open-mode">
              默认打开方式
            </label>
            <select
              id="gwb-open-mode"
              className="gwb-input"
              value={openMode}
              disabled={Boolean(isOrgApp && editingApp && !editingApp.allow_user_open_mode_override)}
              onChange={(e) => setOpenMode(e.target.value as WorkbenchOpenMode)}
            >
              <option value="embedded">应用中心内置标签（推荐 · 多标签保活）</option>
              <option value="external">系统默认浏览器打开（适合 UKey / 重型画布）</option>
            </select>
          </div>

          <div>
            <label className="gwb-field-label" htmlFor="gwb-default-agent">
              默认绑定应用助理（复用专家 / 专家团 / 数字员工）
            </label>
            <select
              id="gwb-default-agent"
              className="gwb-input"
              value={defaultAgentId}
              onChange={(e) => setDefaultAgentId(e.target.value)}
            >
              <option value="">跟随默认通用 AI 助手</option>
              {agents.some((a) => a.kind === 'expert') ? (
                <optgroup label="能力中心 · 专家">
                  {agents
                    .filter((a) => a.kind === 'expert')
                    .map((a) => (
                      <option key={a.agent_id} value={a.agent_id}>
                        {a.name}
                      </option>
                    ))}
                </optgroup>
              ) : null}
              {agents.some((a) => a.kind === 'group') ? (
                <optgroup label="能力中心 · 专家团">
                  {agents
                    .filter((a) => a.kind === 'group')
                    .map((a) => (
                      <option key={a.agent_id} value={a.agent_id}>
                        {a.name}
                      </option>
                    ))}
                </optgroup>
              ) : null}
              {agents.some((a) => a.kind === 'colleague') ? (
                <optgroup label="数字员工">
                  {agents
                    .filter((a) => a.kind === 'colleague')
                    .map((a) => (
                      <option key={a.agent_id} value={a.agent_id}>
                        {a.name}
                      </option>
                    ))}
                </optgroup>
              ) : null}
            </select>
          </div>

          {!editingApp ? (
            <div className="gwb-checkbox-row">
              <label className="gwb-checkbox">
                <input
                  type="checkbox"
                  checked={addToFavorites}
                  onChange={(e) => setAddToFavorites(e.target.checked)}
                />
                <span>加入「我的常用」</span>
              </label>
              <label className="gwb-checkbox">
                <input
                  type="checkbox"
                  checked={pinToDock}
                  disabled={dockFull}
                  onChange={(e) => setPinToDock(e.target.checked)}
                />
                <span>
                  固定到左侧常用{dockFull ? `（已达 ${maxDockItems} 个上限）` : ''}
                </span>
              </label>
            </div>
          ) : null}
        </div>

        <div className="gwb-modal__foot">
          <button type="button" className="gwb-btn-secondary" onClick={onClose}>
            取消
          </button>
          <button type="submit" className="gwb-btn-primary" disabled={saving}>
            {saving ? '保存中…' : editingApp ? '保存修改' : '添加到应用中心'}
          </button>
        </div>
      </form>
    </div>
  );
}
