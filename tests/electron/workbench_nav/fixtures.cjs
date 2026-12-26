'use strict';

// Real-DOM fixtures for the menu-navigation primitives. Pages are served from a
// local HTTP server so navigations, frames, XHR and history behave like a browser.
// The runner skips when no Playwright/browser is available:
//   SWARM_TEST_MODULES   node_modules directory containing `playwright`
//   SWARM_TEST_PLAYWRIGHT  explicit path of a playwright package (fallback)
//   SWARM_TEST_BROWSER     optional browser executable

const http = require('node:http');
const path = require('node:path');
const { once } = require('node:events');

function loadPlaywright() {
  const candidates = [];
  if (process.env.SWARM_TEST_MODULES) candidates.push(path.join(process.env.SWARM_TEST_MODULES, 'playwright'));
  if (process.env.SWARM_TEST_PLAYWRIGHT) candidates.push(process.env.SWARM_TEST_PLAYWRIGHT);
  for (const candidate of candidates) {
    try { return require(candidate); } catch { /* try next */ }
  }
  return null;
}

async function launchBrowser(playwright) {
  const executablePath = process.env.SWARM_TEST_BROWSER || undefined;
  return playwright.chromium.launch({ headless: true, ...(executablePath ? { executablePath } : {}) });
}

async function startSystem(routes) {
  const hits = [];
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://fixture');
    hits.push(`${req.method} ${url.pathname}`);
    const handler = routes[url.pathname];
    if (!handler) { res.writeHead(404); res.end('not found'); return; }
    if (typeof handler === 'string') {
      res.setHeader('Content-Type', 'text/html; charset=utf-8');
      res.end(handler);
      return;
    }
    handler(req, res);
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const origin = `http://127.0.0.1:${server.address().port}`;
  return { origin, hits, close: () => new Promise(resolve => server.close(resolve)) };
}

const json = body => (req, res) => {
  res.setHeader('Content-Type', 'application/json');
  res.end(JSON.stringify(body));
};

// ---- JSP / Bootstrap-admin template (the production failure) ----

const JSP_MENU = `
<li>
  <a href="javascript:;" onclick="opensubul1(6)">
    <div class="parent-icon" style="width:12%;"><i class="bx bx-video-recording"></i></div>
    <div class="menu-title" style="width:75%;">云视频预约</div>
    <div><img id="jtimg1_6" alt="" style="width:16px;height:16px;"></div>
  </a>
  <ul id="subdiv1_6" style="display:none">
    <input type="hidden" id="subvalue1_6" name="subvalue1_6" value="1">
    <li><a href="cloudvideoappointlist"><i class="bx bx-right-arrow-alt"></i>云视频预约待审核</a></li>
    <li><a href="cloudvideoappointeviewedlist"><i class="bx bx-right-arrow-alt"></i>云视频预约已审核</a></li>
  </ul>
</li>
<li><a href="home"><div class="menu-title">首页</div></a></li>
<li><a href="javascript:;" onclick="opensubul1(7)"><div class="menu-title">审批中心</div></a>
  <ul id="subdiv1_7" style="display:none">
    <li><a href="pendingapproval"><i class="bx"></i>待审批</a></li>
    <li><a href="approvedlist"><i class="bx"></i>已通过</a></li>
    <li><a href="deleterecord"><i class="bx"></i>删除记录</a></li>
  </ul>
</li>`;

const TOP_BAR = '<header class="top-header"><nav class="navbar"><a href="#t1">视频任务</a> <a href="#t2">后台管理</a></nav></header>';
const OPEN_SCRIPT = `<script>function opensubul1(n){var u=document.getElementById('subdiv1_'+n);u.style.display=u.style.display==='none'?'block':'none';}</script>`;

function layout({ sidebar, content = '', script = OPEN_SCRIPT, head = '' }) {
  return `<!doctype html><meta charset="utf-8">${head}<body style="margin:0;font:14px sans-serif">${TOP_BAR}`
    + `${sidebar}<div class="page-wrapper" style="margin-left:260px;padding:70px 20px 0">${content}</div>${script}</body>`;
}

const sidebarWrapper = menu => `<div class="sidebar-wrapper" style="position:absolute;left:0;top:50px;width:240px"><ul class="metismenu" id="menu">${menu}</ul></div>`;
const sidebarAside = menu => `<aside style="position:absolute;left:0;top:50px;width:240px"><ul id="menu">${menu}</ul></aside>`;

function jspRoutes(sidebar = sidebarWrapper) {
  const page = title => layout({ sidebar: sidebar(JSP_MENU), content: `<h2>${title}</h2><table><thead><tr><th>编号</th></tr></thead><tbody><tr><td>1</td></tr></tbody></table>` });
  return {
    '/index': page('欢迎'),
    '/cloudvideoappointlist': page('云视频预约待审核'),
    '/cloudvideoappointeviewedlist': page('云视频预约已审核'),
    '/home': page('首页'),
    '/pendingapproval': page('待审批'),
    '/approvedlist': page('已通过'),
    '/deleterecord': page('删除记录'),
  };
}

// ---- other shapes ----

const frameRoutes = () => ({
  '/frameset': '<!doctype html><meta charset="utf-8"><body style="margin:0"><iframe name="menu" src="/left" style="position:absolute;left:0;top:0;width:220px;height:500px;border:0"></iframe>'
    + '<iframe name="main" src="/content-home" style="position:absolute;left:230px;top:0;width:700px;height:500px;border:0"></iframe></body>',
  '/left': '<!doctype html><meta charset="utf-8"><body><ul><li><a href="javascript:;" onclick="var u=document.getElementById(\'s\');u.style.display=u.style.display===\'none\'?\'block\':\'none\'">系统管理</a>'
    + '<ul id="s" style="display:none"><li><a href="/user-list" target="main">用户列表</a></li><li><a href="/role-list" target="main">角色列表</a></li></ul></li>'
    + '<li><a href="/report" target="main">报表中心</a></li><li><a href="/about" target="main">关于</a></li></ul></body>',
  '/content-home': '<!doctype html><meta charset="utf-8"><h2>content home</h2>',
  '/user-list': '<!doctype html><meta charset="utf-8"><h2>用户列表</h2>',
  '/role-list': '<!doctype html><meta charset="utf-8"><h2>角色列表</h2>',
  '/report': '<!doctype html><meta charset="utf-8"><h2>报表中心</h2>',
  '/about': '<!doctype html><meta charset="utf-8"><h2>关于</h2>',
});

const hoverRoutes = () => ({
  '/index': '<!doctype html><meta charset="utf-8"><style>.sub{display:none;position:absolute}.has-sub:hover .sub{display:block}ul{list-style:none;margin:0;padding:0}li{display:inline-block;width:120px}</style>'
    + '<body><nav><ul><li class="has-sub"><a href="#">产品中心</a><ul class="sub"><li><a href="/p1">产品列表</a></li><li><a href="/p2">产品分类</a></li></ul></li>'
    + '<li><a href="/news">新闻</a></li><li><a href="/contact">联系我们</a></li></ul></nav></body>',
  '/p1': '<!doctype html><meta charset="utf-8"><h2>产品列表</h2>',
  '/p2': '<!doctype html><meta charset="utf-8"><h2>产品分类</h2>',
  '/news': '<!doctype html><meta charset="utf-8"><h2>新闻</h2>',
  '/contact': '<!doctype html><meta charset="utf-8"><h2>联系我们</h2>',
});

const blankRoutes = () => ({
  '/index': layout({
    sidebar: sidebarAside('<li><a href="/blank-target" target="_blank">独立窗口页</a></li><li><a href="javascript:;" onclick="window.open(\'/popup-target\')">脚本新窗口</a></li><li><a href="/plain">普通页</a></li>'),
  }),
  '/blank-target': '<!doctype html><meta charset="utf-8"><h2>独立窗口页</h2>',
  '/popup-target': '<!doctype html><meta charset="utf-8"><h2>脚本新窗口</h2>',
  '/plain': '<!doctype html><meta charset="utf-8"><h2>普通页</h2>',
});

const lazyRoutes = () => ({
  '/index': layout({
    sidebar: sidebarAside('<li><a id="lz" href="javascript:;">基础数据</a><ul id="lzbox"></ul></li><li><a href="/other">其他</a></li><li><a href="/more">更多</a></li>'),
    script: `<script>document.getElementById('lz').addEventListener('click',function(){setTimeout(function(){document.getElementById('lzbox').innerHTML='<li><a href="/dict">字典管理</a></li><li><a href="/param">参数设置</a></li>';},300);});</script>`,
  }),
  '/dict': '<!doctype html><meta charset="utf-8"><h2>字典管理</h2>',
  '/param': '<!doctype html><meta charset="utf-8"><h2>参数设置</h2>',
  '/other': '<!doctype html><meta charset="utf-8"><h2>其他</h2>',
  '/more': '<!doctype html><meta charset="utf-8"><h2>更多</h2>',
});

const dialogRoutes = () => ({
  '/index': layout({
    sidebar: sidebarAside('<li><a href="javascript:;" onclick="if(confirm(\'确定离开?\')){location.href=\'/confirmed\'}">带确认的页</a></li><li><a href="/plain">普通页</a></li><li><a href="/more">更多</a></li>'),
  }),
  '/confirmed': '<!doctype html><meta charset="utf-8"><h2>confirmed</h2>',
  '/plain': '<!doctype html><meta charset="utf-8"><h2>普通页</h2>',
  '/more': '<!doctype html><meta charset="utf-8"><h2>更多</h2>',
});

// A leaf whose click handler issues a write and a read query before navigating.
const writeRoutes = () => ({
  '/index': layout({
    sidebar: sidebarAside(
      '<li><a href="javascript:;" id="w1" onclick="fetch(\'/api/x\',{method:\'PUT\'}).catch(function(){});setTimeout(function(){location.href=\'/landed\'},400)">写入页</a></li>'
      + '<li><a href="javascript:;" id="w2" onclick="fetch(\'/api/saveUser\',{method:\'POST\'}).catch(function(){});setTimeout(function(){location.href=\'/landed\'},400)">保存页</a></li>'
      + '<li><a href="javascript:;" id="w3" onclick="fetch(\'/api/listUsers\',{method:\'POST\'}).then(function(){location.href=\'/landed\'})">查询页</a></li>',
    ),
  }),
  '/landed': '<!doctype html><meta charset="utf-8"><h2>landed</h2>',
  '/api/x': json({ ok: 1 }),
  '/api/saveUser': json({ ok: 1 }),
  '/api/listUsers': json({ data: { list: [{ id: 1 }, { id: 2 }], total: 2 } }),
});

// ElementUI-like SPA: no <a>, cursor-driven, route changes through history.pushState.
const spaRoutes = () => ({
  '/app': `<!doctype html><meta charset="utf-8"><style>
.el-menu{position:absolute;left:0;top:0;width:220px;list-style:none;margin:0;padding:0}
.el-menu-item,.el-submenu__title{height:40px;line-height:40px;padding:0 20px;cursor:pointer}
.el-submenu .el-menu{position:static;display:none}.el-submenu.is-opened .el-menu{display:block}
.el-menu-item.is-active{color:#409eff}</style>
<body><ul class="el-menu" role="menu">
<li class="el-menu-item" id="m-home">首页</li>
<li class="el-submenu" id="sub"><div class="el-submenu__title">订单管理</div>
<ul class="el-menu"><li class="el-menu-item" id="m-list">订单列表</li><li class="el-menu-item" id="m-ret">退货订单</li></ul></li>
</ul><div id="view" style="margin-left:240px"><h2>首页</h2></div>
<script>
var view=document.getElementById('view');
function go(path,title,el){history.pushState({},'',path);view.innerHTML='<h2>'+title+'</h2>';document.querySelectorAll('.el-menu-item').forEach(function(x){x.classList.remove('is-active')});el.classList.add('is-active');fetch('/api/list?p='+encodeURIComponent(path));}
document.querySelector('.el-submenu__title').addEventListener('click',function(){document.getElementById('sub').classList.toggle('is-opened')});
document.getElementById('m-home').addEventListener('click',function(){go('/app/home','首页',this)});
document.getElementById('m-list').addEventListener('click',function(){go('/app/orders','订单列表',this)});
document.getElementById('m-ret').addEventListener('click',function(){go('/app/returns','退货订单',this)});
</script></body>`,
  '/api/list': json({ data: { list: [{ id: 1 }, { id: 2 }], total: 2 } }),
});

const ambiguousRoutes = () => ({
  '/index': layout({
    sidebar: sidebarAside('<li><a href="/a1">报表</a></li><li><a href="/a2">报表</a></li><li><a href="/a3">设置</a></li><li><a href="/a4">日志</a></li>'),
  }),
  '/a1': '<!doctype html><meta charset="utf-8"><h2>a1</h2>',
  '/a2': '<!doctype html><meta charset="utf-8"><h2>a2</h2>',
  '/a3': '<!doctype html><meta charset="utf-8"><h2>a3</h2>',
  '/a4': '<!doctype html><meta charset="utf-8"><h2>a4</h2>',
});

// No recognisable menu structure at all.
const noMenuRoutes = () => ({
  '/index': '<!doctype html><meta charset="utf-8"><body><h2>空白页面</h2><p>没有任何菜单</p></body>',
});

// ---- production metismenu wrapper (mm-show on container, click-driven submenu) ----

const METISMENU_SCRIPT = `<script>function opensubul1(n){var u=document.getElementById('subdiv1_'+n);u.style.display=u.style.display==='none'?'block':'none';}</script>`;
const METISMENU_SIDEBAR = `<div id="menuinquest" class="mm-show" style="position:absolute;left:0;top:50px;width:240px">`
  + '<ul id="menus" class="metismenu mm-active" style="list-style:none;margin:0;padding:0">'
  + '<li><a href="javascript:;" onclick="opensubul1(6)" style="display:flex;cursor:pointer">'
  + '<div class="parent-icon" style="width:12%;"><i class="bx"></i></div>'
  + '<div class="menu-title" style="width:75%;">云视频预约</div>'
  + '<div><img alt="" style="width:16px;height:16px;"></div></a>'
  + '<ul id="subdiv1_6" style="display:none">'
  + '<li><a href="cloudvideoappointlist">云视频预约待审核</a></li>'
  + '<li><a href="cloudvideoappointeviewedlist">云视频预约已审核</a></li>'
  + '</ul></li>'
  + '<li><a href="home"><div class="menu-title">首页</div></a></li>'
  + '<li><a href="javascript:;">工作台</a></li>'
  + '<li><a href="javascript:;">智能客服</a></li>'
  + '</ul></div>';

function metismenuRoutes() {
  const page = title => `<!doctype html><meta charset="utf-8"><body style="margin:0;font:14px sans-serif">${TOP_BAR}`
    + `${METISMENU_SIDEBAR}<div class="page-wrapper" style="margin-left:260px;padding:70px 20px 0"><h2>${title}</h2></div>${METISMENU_SCRIPT}</body>`;
  return {
    '/index': page('欢迎'),
    '/cloudvideoappointlist': page('云视频预约待审核'),
    '/cloudvideoappointeviewedlist': page('云视频预约已审核'),
    '/home': page('首页'),
  };
}

// ---- ElementUI collapsed sidebar (54px) with hover-driven popup submenu ----

function elementCollapseRoutes() {
  const page = title => `<!doctype html><meta charset="utf-8"><style>
body{margin:0;font:14px sans-serif}
.el-menu{list-style:none;margin:0;padding:0}
.el-menu--collapse{width:54px;position:absolute;left:0;top:50px}
.el-submenu{position:relative}
.el-submenu__title{width:54px;height:56px;cursor:pointer;display:block;background:#304156;color:#bfcbd9}
.el-menu--vertical{position:absolute;left:54px;top:0;width:200px;display:none;background:#304156;z-index:10}
.el-menu--popup{width:200px;display:block}
.nest-menu{display:block}
.nest-menu a{display:block;width:200px;height:56px;line-height:56px;color:#bfcbd9;text-decoration:none}
.el-menu-item{width:200px;height:56px;line-height:56px;cursor:pointer;background:#304156;color:#bfcbd9;list-style:none}
</style><body>${TOP_BAR}
<ul class="el-menu el-menu--collapse" role="menubar" aria-label="${title}">
  <li class="el-submenu" role="menuitem" aria-haspopup="true">
    <div class="el-submenu__title"><svg class="svg-icon" width="20" height="20"><rect width="20" height="20" fill="#bfcbd9"/></svg><span style="visibility:hidden;display:inline-block;width:0;height:0;overflow:hidden" title="云证明工作台">云证明工作台</span><i class="el-submenu__icon-arrow" style="display:none"></i></div>
    <div class="el-menu--vertical">
      <ul class="el-menu el-menu--popup" role="menu">
        <div class="nest-menu"><a href="/staging/proofApply"><li role="menuitem" class="el-menu-item">证明申请</li></a></div>
        <div class="nest-menu"><a href="/staging/proofApplyPublic"><li role="menuitem" class="el-menu-item">证明申请（公众）</li></a></div>
      </ul>
    </div>
  </li>
  <li class="el-submenu" role="menuitem" aria-haspopup="true">
    <div class="el-submenu__title"><svg class="svg-icon" width="20" height="20"><rect width="20" height="20" fill="#bfcbd9"/></svg><span style="visibility:hidden;display:inline-block;width:0;height:0;overflow:hidden" title="系统管理">系统管理</span></div>
    <div class="el-menu--vertical"><ul class="el-menu el-menu--popup" role="menu"></ul></div>
  </li>
</ul>
<script>
document.querySelectorAll('.el-submenu').forEach(function (li) {
  var popup = li.querySelector('.el-menu--vertical');
  li.addEventListener('mouseenter', function () { li.classList.add('is-opened'); popup.style.display = 'block'; });
  li.addEventListener('mouseleave', function () { li.classList.remove('is-opened'); popup.style.display = 'none'; });
});
</script>
<div class="page-wrapper" style="margin-left:260px;padding:70px 20px 0"><h2>${title}</h2></div></body>`;
  return {
    '/index': page('欢迎'),
    '/staging/proofApply': page('证明申请'),
    '/staging/proofApplyPublic': page('证明申请（公众）'),
  };
}

// ---- unstable animated target to exercise the coordinate-click fallback ----

function unstableRoutes() {
  return {
    '/index': '<!doctype html><meta charset="utf-8"><style>'
      + '@keyframes wob{from{transform:translateX(0)}to{transform:translateX(1px)}}'
      + '#wobble{display:inline-block;padding:12px 20px;margin:40px;cursor:pointer;background:#eef;'
      + 'animation:wob 60ms infinite alternate}</style>'
      + '<body><div id="wobble" role="menuitem" onclick="history.pushState({}, \'\', \'/clicked\')">抖动菜单</div>'
      + '<div><a href="/other">其他</a></div><div><a href="/more">更多</a></div></body>',
    '/clicked': '<!doctype html><meta charset="utf-8"><h2>已点击</h2>',
    '/other': '<!doctype html><meta charset="utf-8"><h2>其他</h2>',
    '/more': '<!doctype html><meta charset="utf-8"><h2>更多</h2>',
  };
}

// ---- Vue/RuoYi SPA cold boot after goto: /getRouters arrives before the real business list API ----

function spaColdBootRoutes() {
  const index = layout({
    sidebar: sidebarAside('<li><a href="/staging/proofApply">证明申请</a></li><li><a href="/home">首页</a></li><li><a href="/more">更多</a></li>'),
  });
  const target = `<!doctype html><meta charset="utf-8"><body style="margin:0;font:14px sans-serif">
<div id="app"><h2>证明申请</h2><div id="grid">loading...</div></div>
<script>
fetch('/cloudcertify/getRouters').then(function(r){return r.json()}).then(function(){
  setTimeout(function(){
    fetch('/cloudcertify/cert/application/list?pageNum=1&pageSize=10')
      .then(function(r){return r.json()})
      .then(function(body){
        document.getElementById('grid').innerHTML =
          '<table><thead><tr><th>事项名称</th></tr></thead><tbody><tr><td>' + body.rows[0].itemName + '</td></tr></tbody></table>';
      });
  }, 600);
});
</script></body>`;
  return {
    '/index': index,
    '/home': '<!doctype html><meta charset="utf-8"><h2>首页</h2>',
    '/more': '<!doctype html><meta charset="utf-8"><h2>更多</h2>',
    '/staging/proofApply': target,
    '/cloudcertify/getRouters': json({ code: 200, data: [{ path: '/staging', component: 'Layout', meta: { title: '云证明工作台' } }] }),
    '/cloudcertify/cert/application/list': json({ code: 200, total: 2, rows: [{ id: 1, itemName: '测试事项' }, { id: 2, itemName: '招标核准' }] }),
  };
}

module.exports = {
  JSP_MENU, ambiguousRoutes, blankRoutes, dialogRoutes, elementCollapseRoutes, frameRoutes, hoverRoutes,
  jspRoutes, lazyRoutes, launchBrowser, loadPlaywright, metismenuRoutes, noMenuRoutes, sidebarAside,
  sidebarWrapper, spaColdBootRoutes, spaRoutes, startSystem, unstableRoutes, writeRoutes,
};
