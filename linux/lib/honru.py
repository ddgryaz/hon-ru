#!/usr/bin/env python3
"""Операции для linux/apply.sh: merge, cfg, onlaunch.

Работаем с байтами: .str приходят в UTF-8 (часть с BOM) и всегда с CRLF,
а startup.cfg игра пишет в UTF-16LE. Перекодировать нельзя - движок
перестанет их читать.
"""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                '..', '..', 'tools'))
from strfile import parse_str, lookup  # noqa: E402


def sniff(data):
    """Возвращает (кодировка, BOM) по сигнатуре в начале файла."""
    if data.startswith(b'\xff\xfe'):
        return 'utf-16-le', b'\xff\xfe'
    if data.startswith(b'\xfe\xff'):
        return 'utf-16-be', b'\xfe\xff'
    if data.startswith(b'\xef\xbb\xbf'):
        return 'utf-8', b'\xef\xbb\xbf'
    return 'utf-8', b''


def cmd_merge(base_path, ru_path, dst):
    """Собирает файл строк: база из архива игры + русские значения сверху.

    База обязательно берётся из resources0.jz, а не из bundle/: файл на диске
    заменяет архивный целиком, без отката к нему по отсутствующим ключам.
    Если положить один bundle/, все ключи, которых в нём нет (а игра их
    добавляет с каждым патчем), исчезнут из интерфейса вместе с английским
    текстом. Пустые значения в bundle/ по той же причине игнорируются.
    """
    stem = os.path.basename(ru_path)
    for suffix in ('_en.str', '.str'):
        if stem.endswith(suffix):
            stem = stem[:-len(suffix)]
            break

    with open(base_path, 'rb') as fh:
        base_raw = fh.read()
    bom = b'\xef\xbb\xbf' if base_raw.startswith(b'\xef\xbb\xbf') else b''
    base = parse_str(base_raw)

    with open(ru_path, 'rb') as fh:
        ru = parse_str(fh.read())

    ru_lower = {}
    for k, v in ru.items():
        if v:
            ru_lower.setdefault(k.lower(), v)

    translated = kept = 0
    for key in base:
        value = lookup(key, ru, ru_lower)
        if value:
            base[key] = value
            translated += 1
        else:
            kept += 1

    lines = ['%s\t\t%s' % (k, v) for k, v in base.items()]
    with open(dst, 'wb') as fh:
        fh.write(bom + '\r\n'.join(lines).encode('utf-8'))

    print('  %-24s translated %5d, english %4d'
          % (stem, translated, kept))


def cmd_cfg(path, pairs, save_to=''):
    """Выставляет SetSave "<имя>" "<значение>" в startup.cfg.

    Кодировка сохраняется как есть: игра пишет этот файл в UTF-16LE.

    Исходные значения запоминаются в отдельный файл, а не копией всего
    startup.cfg: игра держит в нём свои настройки (хоткеи, графику, звук) и
    постоянно их дописывает, поэтому откат целого файла через неделю вернул
    бы пользователя к состоянию на день установки.
    """
    with open(path, 'rb') as fh:
        data = fh.read()
    enc, bom = sniff(data)
    text = data[len(bom):].decode(enc)
    newline = '\r\n' if '\r\n' in text else '\n'
    lines = text.split(newline)

    changed = []
    previous = {}
    for name, value in pairs:
        want = 'SetSave "%s" "%s"' % (name, value)
        found = False
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.lower().startswith('setsave "%s"' % name.lower()):
                found = True
                if stripped != want:
                    previous[name] = stripped
                    lines[i] = want
                    changed.append('%s -> %s' % (name, value))
                break
        if not found:
            previous[name] = ''      # строки не было, при откате удалим
            insert_at = len(lines)
            while insert_at > 0 and not lines[insert_at - 1].strip():
                insert_at -= 1
            lines.insert(insert_at, want)
            changed.append('%s -> %s (added)' % (name, value))

    if not changed:
        print('  startup.cfg: already set, no changes')
        return

    # Пишем только то, что было до нас, и только при первом вмешательстве
    if save_to and previous and not os.path.exists(save_to):
        with open(save_to, 'w', encoding='utf-8') as fh:
            for name, line in previous.items():
                fh.write('%s\t%s\n' % (name, line))

    out = bom + newline.join(lines).encode(enc)
    tmp = path + '.tmp'
    with open(tmp, 'wb') as fh:
        fh.write(out)
    os.replace(tmp, path)
    for item in changed:
        print('  startup.cfg: %s' % item)


def cmd_cfg_restore(path, saved):
    """Возвращает в startup.cfg значения, сохранённые при установке."""
    if not os.path.exists(saved):
        print('  startup.cfg: nothing to restore')
        return
    with open(saved, encoding='utf-8') as fh:
        previous = [l.rstrip('\n').split('\t', 1) for l in fh if l.strip()]

    with open(path, 'rb') as fh:
        data = fh.read()
    enc, bom = sniff(data)
    text = data[len(bom):].decode(enc)
    newline = '\r\n' if '\r\n' in text else '\n'
    lines = text.split(newline)

    restored = 0
    for name, original in previous:
        for i, line in enumerate(lines):
            if line.strip().lower().startswith('setsave "%s"' % name.lower()):
                if original:
                    lines[i] = original
                else:
                    lines.pop(i)
                restored += 1
                break

    with open(path + '.tmp', 'wb') as fh:
        fh.write(bom + newline.join(lines).encode(enc))
    os.replace(path + '.tmp', path)
    os.remove(saved)
    print('  startup.cfg: restored %d values' % restored)


def game_running(pattern):
    """Запущен ли лаунчер.

    Ищем по имени процесса, а не по командной строке: пути к игре содержат
    "Juvio", и поиск по -f находил сам этот скрипт.
    """
    import subprocess
    try:
        rc = subprocess.run(['pgrep', '-x', pattern],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL).returncode
        return rc == 0
    except OSError:
        return False


def main():
    if len(sys.argv) < 2:
        sys.exit('usage: honru.py {merge,cfg} ...')
    if sys.argv[1] == 'merge':
        cmd_merge(sys.argv[2], sys.argv[3], sys.argv[4])
    elif sys.argv[1] == 'onlaunch':
        cmd_onlaunch(sys.argv[2], sys.argv[8:], sys.argv[3].split(','),
                     sys.argv[4], float(sys.argv[5]), sys.argv[6],
                     sys.argv[7] == '1')
    elif sys.argv[1] == 'cfg':
        pairs = [tuple(a.split('=', 1)) for a in sys.argv[4:]]
        cmd_cfg(sys.argv[2], pairs, sys.argv[3])
    elif sys.argv[1] == 'cfg-restore':
        cmd_cfg_restore(sys.argv[2], sys.argv[3])
    else:
        sys.exit('unknown subcommand: %s' % sys.argv[1])



def cmd_onlaunch(stage, targets, suffixes, logdir, timeout, pattern, probe=False):
    """Следит за всеми запусками игры из одного окна Juvio."""
    import glob
    import signal
    import time

    sources = {}
    for name in sorted(os.listdir(stage)):
        path = os.path.join(stage, name)
        # В stage лежит ещё подкаталог base/ с распакованным архивом
        if not name.endswith('_en.str') or not os.path.isfile(path):
            continue
        with open(path, 'rb') as fh:
            sources[name] = fh.read()

    plan = []
    for target in targets:
        for name, blob in sources.items():
            base = name[:-len('_en.str')]
            for suffix in suffixes:
                plan.append((os.path.join(target, base + suffix), blob))

    def newest_log():
        logs = glob.glob(os.path.join(logdir, '*.log'))
        try:
            return max(logs, key=os.path.getmtime, default=None)
        except OSError:
            # Лог могли удалить между поиском и stat. Повторим на следующем шаге.
            return None

    # Лаунчер может быть уже открыт. Пропускаем только старую часть лога.
    current = os.environ.get('HON_BASELINE_LOG') or None
    position = int(os.environ.get('HON_BASELINE_SIZE', 0))
    if 'HON_BASELINE_LOG' not in os.environ:
        current = newest_log()
        position = os.path.getsize(current) if current else 0

    start = b'Transitioning to STATUS_PLAYING'
    end = b'The game process ended'
    carry = b''
    playing = False

    def read_event():
        nonlocal current, position, carry
        # Между запусками игры лаунчер может перейти на новый журнал.
        path = current if playing else newest_log()
        if not path:
            return None
        try:
            with open(path, 'rb') as fh:
                if path != current or os.fstat(fh.fileno()).st_size < position:
                    current, position, carry = path, 0, b''
                fh.seek(position)
                chunk = fh.read()
                position = fh.tell()
        except OSError:
            return None
        if not chunk:
            return None
        data = carry + chunk
        play, stop = data.rfind(start), data.rfind(end)
        # Запись может оборваться посреди маркера.
        remainder = data[max(play, stop) + 1:]
        carry = remainder[-max(len(start), len(end)):]
        if play != stop:
            return play > stop
        return None

    def archive_changed():
        if 'HON_ARCHIVE' not in os.environ:
            return False
        try:
            st = os.stat(os.environ['HON_ARCHIVE'])
            stamp = '%d/%d' % (st.st_size, int(st.st_mtime))
            return stamp != os.environ.get('HON_ARCHIVE_STAMP')
        except OSError:
            return True

    probes = []

    def place():
        written = 0
        for path, blob in plan:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'wb') as fh:
                    fh.write(blob)
                written += 1
            except OSError as exc:
                print('  cannot write %s: %s' % (path, exc))
        print('  game started, files written: %d' % written)
        if probe:
            import subprocess
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'probe.py')
            for target in targets:
                if os.path.isdir(target):
                    probes.append(subprocess.Popen(
                        [sys.executable, '-u', script, target, str(time.time()), '90']))

    def remove():
        for pr in probes:
            if pr.poll() is None:
                pr.terminate()
            pr.wait()
        probes.clear()
        removed = 0
        for path, _ in plan:
            try:
                os.remove(path)
                removed += 1
            except FileNotFoundError:
                pass
            except OSError as exc:
                print('  cannot remove %s: %s' % (path, exc))
        for target in targets:
            try:
                os.rmdir(target)
            except OSError:
                pass
        print('  files removed: %d' % removed)

    def stop_script(signum, frame):
        raise KeyboardInterrupt

    for sig in (signal.SIGTERM, signal.SIGHUP):
        try:
            signal.signal(sig, stop_script)
        except (OSError, ValueError):
            pass

    print('  waiting for Play in the launcher')
    seen = False
    deadline = time.monotonic() + timeout
    check_process = 0
    absent = 0
    try:
        # Таймаут нужен только до появления лаунчера.
        while seen or time.monotonic() < deadline:
            event = read_event()
            if event and not playing:
                if archive_changed():
                    print('  game patched, restart the launcher to load the translation')
                    return
                seen = playing = True
                place()
            elif event is False and playing:
                # После выхода Juvio почти сразу проверяет каталог игры.
                remove()
                playing = False

            now = time.monotonic()
            if now >= check_process:
                check_process = now + 0.5
                if game_running(pattern):
                    seen, absent = True, 0
                elif seen:
                    absent += 1
                    if absent >= 6:
                        return
            time.sleep(0.05 if playing else 0.02)
        print('  timed out waiting for the launcher')
    except KeyboardInterrupt:
        print('  interrupted')
    finally:
        if playing:
            remove()


if __name__ == '__main__':
    main()
