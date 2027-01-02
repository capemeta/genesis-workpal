export type SkillContentSegment =
  | { kind: 'text'; value: string }
  | { kind: 'skill'; name: string };

const SKILL_MARKER_RE = /\{\{skill:([^}]+)\}\}/g;
const ASCII_IDENT_CHAR_RE = /[A-Za-z0-9_-]/;

export function resolveSkillDisplayName(
  skillName: string,
  displayNames?: Record<string, string> | null,
): string {
  const key = skillName.trim();
  if (!key) return skillName;
  const display = displayNames?.[key];
  return typeof display === 'string' && display.trim().length > 0 ? display.trim() : key;
}

function findInlineSkillOccurrence(text: string, needle: string): number {
  if (!needle) return -1;
  let searchFrom = 0;
  while (searchFrom <= text.length - needle.length) {
    const idx = text.indexOf(needle, searchFrom);
    if (idx === -1) return -1;
    const prevChar = idx > 0 ? text[idx - 1] : '';
    const nextChar = idx + needle.length < text.length ? text[idx + needle.length] : '';
    const prevBoundaryOk = !prevChar || !ASCII_IDENT_CHAR_RE.test(prevChar);
    const nextBoundaryOk = !nextChar || !ASCII_IDENT_CHAR_RE.test(nextChar);
    if (prevBoundaryOk && nextBoundaryOk) {
      return idx;
    }
    searchFrom = idx + 1;
  }
  return -1;
}

/**
 * Tokenize user message content into plain text and skill chips.
 *
 * 1. Optimistic user messages contain explicit `{{skill:slug}}` markers.
 * 2. History-restored messages have `{{skill:...}}` stripped on send while preserving
 *    structured `message.skills`; reconstruct inline chips cleanly so sent and
 *    reloaded messages match the composer chip presentation.
 */
export function tokenizeMessageSkillContent(
  content: string,
  skills?: readonly string[] | null,
): SkillContentSegment[] {
  const normalizedSkills = Array.from(
    new Set(
      (skills ?? [])
        .filter((item): item is string => typeof item === 'string')
        .map((item) => item.trim())
        .filter(Boolean),
    ),
  );

  SKILL_MARKER_RE.lastIndex = 0;
  if (SKILL_MARKER_RE.test(content)) {
    SKILL_MARKER_RE.lastIndex = 0;
    const segments: SkillContentSegment[] = [];
    let lastIndex = 0;
    let match: RegExpExecArray | null;
    while ((match = SKILL_MARKER_RE.exec(content)) !== null) {
      if (match.index > lastIndex) {
        const prefix = content.slice(lastIndex, match.index);
        if (prefix) segments.push({ kind: 'text', value: prefix });
      }
      const slug = match[1].trim();
      if (slug) {
        segments.push({ kind: 'skill', name: slug });
      }
      lastIndex = SKILL_MARKER_RE.lastIndex;
      // Consume one optional immediate ASCII space after a chip because the chip has right margin.
      if (content[lastIndex] === ' ') {
        lastIndex += 1;
      }
    }
    if (lastIndex < content.length) {
      segments.push({ kind: 'text', value: content.slice(lastIndex) });
    }
    return segments;
  }

  if (normalizedSkills.length === 0) {
    return content ? [{ kind: 'text', value: content }] : [];
  }

  let segments: SkillContentSegment[] = content ? [{ kind: 'text', value: content }] : [];
  const unmatchedSkills: string[] = [];

  for (const slug of normalizedSkills) {
    let matched = false;
    const nextSegments: SkillContentSegment[] = [];
    for (const seg of segments) {
      if (matched || seg.kind !== 'text') {
        nextSegments.push(seg);
        continue;
      }
      const idx = findInlineSkillOccurrence(seg.value, slug);
      if (idx === -1) {
        nextSegments.push(seg);
        continue;
      }
      matched = true;
      const before = seg.value.slice(0, idx);
      let after = seg.value.slice(idx + slug.length);
      if (after.startsWith(' ')) {
        after = after.slice(1);
      }
      if (before) nextSegments.push({ kind: 'text', value: before });
      nextSegments.push({ kind: 'skill', name: slug });
      if (after) nextSegments.push({ kind: 'text', value: after });
    }
    segments = nextSegments;
    if (!matched) {
      unmatchedSkills.push(slug);
    }
  }

  if (unmatchedSkills.length > 0) {
    return [
      ...unmatchedSkills.map((name): SkillContentSegment => ({ kind: 'skill', name })),
      ...segments,
    ];
  }

  return segments;
}

/**
 * Convert user message content with `{{skill:slug}}` markers into clean
 * clipboard text using localized display names instead of raw template tokens.
 */
export function formatSkillMessageForCopy(
  content: string,
  displayNames?: Record<string, string> | null,
): string {
  if (!content.includes('{{skill:')) return content;
  return content.replace(/\{\{skill:([^}]+)\}\}(?!\s|$)/g, (_m, slug: string) => {
    return `${resolveSkillDisplayName(slug, displayNames)} `;
  }).replace(/\{\{skill:([^}]+)\}\}/g, (_m, slug: string) => {
    return resolveSkillDisplayName(slug, displayNames);
  });
}
