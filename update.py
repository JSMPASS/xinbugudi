# -*- coding: utf-8 -*-
"""就地更新 v2：按文件 SHA 精确比对，只下载真正变化的文件。

相比 v1 的改进：
  - 用 git tree 接口一次拿到全仓文件 SHA，逐个比对（blob SHA 可本地计算，不用 git）
  - 只下载变化的文件，没改的一个字节都不拉
  - 模板图片（templates/*.png）也纳入更新
  - 大文件（模型 .onnx 等）默认跳过，避免每次拉几十 MB

用法：双击 update.bat，或 python update.py [--check] [--force]
"""
import hashlib
import io
import json
import os
import shutil
import sys
import time
import urllib.request

REPO = 'JSMPASS/xinbugudi'
BRANCH = 'main'
SYNC_DIRS = ['00_program', '03_portable/program']
MAX_BYTES = 6 * 1024 * 1024      # 超过 6MB 的文件跳过（模型等）
SKIP_EXT = ('.onnx',)            # 明确的模型文件永不自动更新
HERE = os.path.dirname(os.path.abspath(__file__))
VER_FILE = os.path.join(HERE, 'version.txt')
UA = {'User-Agent': 'petitplanet-helper-updater'}


def api(path):
    req = urllib.request.Request('https://api.github.com/repos/%s/%s' % (REPO, path),
                                 headers=UA)
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode('utf-8'))


def blob_sha(data):
    """git blob SHA：sha1('blob <len>\\0' + content)。用来和远端 SHA 比对。"""
    h = hashlib.sha1()
    h.update(b'blob %d\0' % len(data))
    h.update(data)
    return h.hexdigest()


def head_sha():
    return api('commits/' + BRANCH)['sha']


def tree(branch):
    return api('git/trees/%s?recursive=1' % branch).get('tree', [])


def raw(path):
    url = 'https://raw.githubusercontent.com/%s/%s/%s' % (REPO, BRANCH, path)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def wanted(path):
    """只更新 00_program 下的文件；大文件和模型跳过。"""
    if not path.startswith('00_program/'):
        return False
    low = path.lower()
    if low.endswith(SKIP_EXT):
        return False
    return True


def main():
    check_only = '--check' in sys.argv
    force = '--force' in sys.argv
    print('仓库：https://github.com/%s（%s）' % (REPO, BRANCH))
    try:
        head = api('commits/' + BRANCH)
        sha, msg = head['sha'], head['commit']['message'].splitlines()[0]
        when = head['commit']['committer']['date']
        nodes = tree(BRANCH)
    except Exception as e:
        print('[失败] 连不上 GitHub：%s' % e)
        return 2

    cur = ''
    if os.path.exists(VER_FILE):
        cur = io.open(VER_FILE, encoding='utf-8').read().strip()
    print('远端最新：%s  %s' % (sha[:8], when))
    print('              %s' % msg)
    print('本机版本：%s' % (cur[:8] if cur else '(未记录)'))
    if cur == sha and not force:
        print('已是最新，无需更新。')
        return 0
    if check_only:
        print('有新版本，可运行 update.bat 更新。')
        return 1

    todo = []
    for n in nodes:
        p = n.get('path', '')
        if n.get('type') != 'blob' or not wanted(p):
            continue
        if n.get('size', 0) > MAX_BYTES:
            print('  跳过（过大）%s  %.1f MB' % (p, n['size'] / 1048576.0))
            continue
        local = os.path.join(HERE, '00_program', os.path.basename(p)) \
            if p.count('/') == 1 else os.path.join(HERE, p.replace('/', os.sep))
        if os.path.exists(local):
            with open(local, 'rb') as f:
                if blob_sha(f.read()) == n['sha']:
                    continue          # 内容一致，不下载
        todo.append((p, n['sha']))

    if not todo:
        print('所有文件都已是最新内容。')
        with io.open(VER_FILE, 'w', encoding='utf-8') as f:
            f.write(sha)
        return 0

    print('需要更新 %d 个文件：' % len(todo))
    stamp = time.strftime('%Y%m%d_%H%M%S')
    backup = os.path.join(HERE, '_backup_%s' % stamp)
    done = 0
    for p, _ in todo:
        try:
            data = raw(p)
        except Exception as e:
            print('  [跳过] %s：%s' % (p, e))
            continue
        rel = p[len('00_program/'):]
        for d in SYNC_DIRS:
            tdir = os.path.join(HERE, d.replace('/', os.sep), os.path.dirname(rel))
            if not os.path.isdir(tdir):
                continue
            dst = os.path.join(tdir, os.path.basename(rel))
            if os.path.exists(dst):
                bdir = os.path.join(backup, d.replace('/', os.sep))
                os.makedirs(bdir, exist_ok=True)
                shutil.copy2(dst, os.path.join(bdir, os.path.basename(rel)))
            with open(dst, 'wb') as f:
                f.write(data)
        done += 1
        print('  更新 %s' % rel)

    with io.open(VER_FILE, 'w', encoding='utf-8') as f:
        f.write(sha)
    print('\n完成：%d 个文件，备份在 %s' % (done, os.path.basename(backup)))
    print('请重新启动程序生效。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
