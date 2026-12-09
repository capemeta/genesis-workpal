import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { build } from 'esbuild';

let buildSessionPreviewRawUrl;
let canPreviewMediaItem;
let resolveMediaItemArtifact;
let previewKind;

before(async () => {
  await build({
    entryPoints: [
      'src/genesis/office/mediaAttachmentPreview.ts',
      'src/components/ArtifactsPanel/filePreviewModel.ts',
    ],
    bundle: true,
    splitting: true,
    platform: 'node',
    format: 'esm',
    packages: 'external',
    jsx: 'automatic',
    loader: { '.svg': 'dataurl', '.png': 'dataurl', '.css': 'empty' },
    define: { 'import.meta.env': '{}' },
    outExtension: { '.js': '.mjs' },
    outdir: 'node_modules/.cache/media-attachment-preview',
  });
  ({
    buildSessionPreviewRawUrl,
    canPreviewMediaItem,
    resolveMediaItemArtifact,
  } = await import('../node_modules/.cache/media-attachment-preview/genesis/office/mediaAttachmentPreview.mjs'));
  ({ previewKind } = await import(
    '../node_modules/.cache/media-attachment-preview/components/ArtifactsPanel/filePreviewModel.mjs'
  ));
});

test('resolves a desktop PDF attachment with session_id query and pdf preview kind', () => {
  const artifact = resolveMediaItemArtifact(
    {
      type: 'document',
      filename: '政务领域人工智能大模型部署应用指引.pdf',
      displayName: '政务领域人工智能大模型部署应用指引',
      mimeType: 'application/pdf',
      path: 'C:\\Users\\demo\\Desktop\\政务领域人工智能大模型部署应用指引.pdf',
      sizeBytes: 2048,
    },
    { sessionId: 'sess-123' },
  );

  assert.ok(artifact);
  assert.equal(artifact.name, '政务领域人工智能大模型部署应用指引.pdf');
  assert.equal(artifact.path, 'C:\\Users\\demo\\Desktop\\政务领域人工智能大模型部署应用指引.pdf');
  assert.equal(artifact.size, 2048);
  assert.equal(previewKind(artifact), 'pdf');
  assert.equal(
    artifact.downloadUrl,
    buildSessionPreviewRawUrl('C:\\Users\\demo\\Desktop\\政务领域人工智能大模型部署应用指引.pdf', 'sess-123'),
  );
  assert.ok(artifact.downloadUrl.includes('session_id=sess-123'));
});

test('falls back to matching session asset path by clientId when item.path is missing', () => {
  const item = {
    type: 'document',
    filename: 'report.docx',
    mimeType: '',
    clientId: 'draft-42',
  };
  const sessionAssets = [
    {
      asset_id: 'asset-1',
      name: 'report',
      kind: 'document',
      path: 'D:\\docs\\report.docx',
      source: 'upload',
      created_at: 1,
      client_id: 'draft-42',
    },
  ];
  assert.equal(canPreviewMediaItem(item, sessionAssets), true);
  const artifact = resolveMediaItemArtifact(item, { sessionId: 'sess-42', sessionAssets });
  assert.ok(artifact);
  assert.equal(artifact.path, 'D:\\docs\\report.docx');
  assert.equal(previewKind(artifact), 'docx');
});

test('supports inline base64 fallback before persistence completes', () => {
  const artifact = resolveMediaItemArtifact({
    type: 'image',
    filename: 'chart.png',
    mimeType: 'image/png',
    base64Data: 'iVBORw0KGgo=',
  });
  assert.ok(artifact);
  assert.equal(artifact.downloadUrl, 'data:image/png;base64,iVBORw0KGgo=');
  assert.equal(previewKind(artifact), 'image');
});

test('returns null when item has no path, url, or base64 content', () => {
  assert.equal(canPreviewMediaItem({ type: 'document', filename: 'empty.pdf', mimeType: 'application/pdf' }), false);
  assert.equal(
    resolveMediaItemArtifact({ type: 'document', filename: 'empty.pdf', mimeType: 'application/pdf' }),
    null,
  );
});
