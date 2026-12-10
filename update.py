# -*- coding: utf-8 -*-
"""就地更新：从 GitHub 拉最新源码覆盖本机的 00_program / 03_portable/program。

只下载源码文件（十几个 .py，约 100KB），不下载整个仓库（含 Python 运行时 125MB）。
不需要令牌：仓库是公开的。

用法：双击 update.bat，或  python update.py [--check]
"""
import io
import json
import os
import shutil
import sys
import time
import urllib.request

REPO = 'JSMPASS/xinbugudi'
BRANCH = 'main'
SRC_DIR = '00_program'
MIRRORS = ['03_portable/program']        # 这些目录是同一份代码的副本
HERE = os.path.dirname(os.path.abspath(__file__))
VER_FILE = os.path.join(HERE, 'version.txt')
UA = {'User-Agent': 'petitplanet-helper-updater'}


def api(path):
    url = 'https://api.github.com/repos/%s/%s' % (REPO, path)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode('utf-8'))


def get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def local_sha():
    try:
        with io.open(VER_FILE, encoding='utf-8') as f:
            return f.read().strip()
    except Exception:
        return ''


def main():
    check_only = '--check' in sys.argv
    print('仓库：https://github.com/%s（分支 %s）' % (REPO, BRANCH))
    try:
        head = api('commits/' + BRANCH)
        sha = head['sha']
        msg = head['commit']['message'].splitlines()[0]
        when = head['commit']['committer']['date']
    except Exception as e:
        print('[失败] 连不上 GitHub：%s' % e)
        return 2

    cur = local_sha()
    print('远端最新：%s  %s' % (sha[:8], when))
    print('              %s' % msg)
    print('本机版本：%s' % (cur[:8] if cur else '(未记录)'))
    if cur == sha:
        print('已是最新，无需更新。')
        return 0
    if check_only:
        print('有新版本，可运行 update.bat 更新。')
        return 1

    try:
        items = api('contents/%s?ref=%s' % (SRC_DIR, BRANCH))
    except Exception as e:
        print('[失败] 取文件列表失败：%s' % e)
        return 2

    files = [it for it in items if it.get('type') == 'file']
    print('需要下载 %d 个文件…' % len(files))
    stamp = time.strftime('%Y%m%d_%H%M%S')
    backup = os.path.join(HERE, '_backup_%s' % stamp)
    got = 0
    for it in files:
        name = it['name']
        if not name.lower().endswith(('.py', '.json', '.md')):
            continue
        try:
            data = get(it['download_url'])
        except Exception as e:
            print('  [跳过] %s: %s' % (name, e))
            continue
        for d in [SRC_DIR] + MIRRORS:
            target_dir = os.path.join(HERE, d.replace('/', os.sep))
            if not os.path.isdir(target_dir):
                continue
            dst = os.path.join(target_dir, name)
            if os.path.exists(dst):
                bdir = os.path.join(backup, d.replace('/', os.sep))
                os.makedirs(bdir, exist_ok=True)
                shutil.copy2(dst, os.path.join(bdir, name))
            io.open(dst, 'wb').write(data)
        got += 1
        print('  更新 %s' % name)

    with io.open(VER_FILE, 'w', encoding='utf-8') as f:
        f.write(sha)
    print('\n完成：%d 个文件已更新，旧文件备份在 %s' % (got, os.path.basename(backup)))
    print('请重新启动程序生效。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
