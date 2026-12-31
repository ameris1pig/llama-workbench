"""Build self-contained release files compatible with the v0.9.5 manifest."""
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULES = ('host_probe', 'inference_metrics', 'usage_store', 'builtin_models', 'web_routes')
UI = (
    'ui_theme.css',
    'ui_base.js',
    'ui_context.js',
    'ui_dashboard.js',
    'ui_monitor.js',
    'ui_engines.js',
    'ui_api.js',
    'ui_actions.js',
    'ui_poll.js',
    'ui_update.js',
    'ui_access.js',
)


def render_html(base=HERE):
    html = (base / 'index.html').read_text(encoding='utf-8')
    if '/* wb-include: ' not in html:
        return html.encode()
    for name in UI:
        slot = '/* wb-include: ' + name + ' */'
        if html.count(slot) != 1:
            raise ValueError('页面资源标记缺失或重复：' + name)
        html = html.replace(slot, (base / name).read_text(encoding='utf-8').rstrip('\n'))
    if '/* wb-include: ' in html:
        raise ValueError('存在未声明的页面资源')
    return html.encode()


def render_server(base=HERE):
    # Source installations import normal Python modules. The older updater only
    # accepts 27 fixed paths, so inline those modules at their import sites.
    code = (base / 'server.py').read_text(encoding='utf-8')
    for name in MODULES:
        pattern = r'^from ' + re.escape(name) + r' import [^\n]+$'
        source = (base / (name + '.py')).read_text(encoding='utf-8')
        code, count = re.subn(pattern, lambda _: '# '+name+'.py\n'+source, code, flags=re.M)
        if count != 1:
            raise ValueError('模块导入标记缺失或重复：' + name)
    compile(code, 'server.py', 'exec')
    return code.encode()


def write_member(archive, path, member):
    if path.name == 'server.py':
        archive.writestr(member, render_server(path.parent))
    elif path.name == 'index.html':
        archive.writestr(member, render_html(path.parent))
    else:
        archive.write(path, member)
