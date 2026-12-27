#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""個人の記録（建玉・資金・取引の記録）を、非公開のリポジトリ fx-navi-private に置くための出し入れ。GitHub Actions で使う。

  python engine/private_repo.py open   … 実行の最初。非公開の場所を使えるようにし、エンジンへ知らせる
  python engine/private_repo.py save   … 実行の最後。非公開の場所へ保存する

段階は data/private.json の mode で決まる:
  mirror … 非公開の場所が正本。公開の場所にも同じ物を残す（いつでも戻せる・Carry Navi が今までどおり読める）
  only   … 公開の場所には置かない（公開の status.json からも個人の情報を抜く）
鍵（Secrets の PRIVATE_DATA_TOKEN）が無い間は何もしない＝今までと同じ動き。
鍵があるのに開けなかった時は PRIVATE_STATE=fail を渡す。エンジンは「建玉なし」とは扱わず、LINEとメールで知らせる。
"""
import hashlib, json, os, shutil, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = ("positions.json", "account.json", "entry_log.json", "margin_alert.json", "line_pending.json")   # 両方の場所にある物
SYNC = "sync.json"                                       # 最後に写した時の公開側の状態（公開側へ直接書かれた分を見つけるため）


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write(path, obj):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(path + ".tmp", path)


def digest(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def mode(root=ROOT):
    return "only" if (read(os.path.join(root, "data", "private.json")) or {}).get("mode") == "only" else "mirror"


def merge_positions(priv, pub, known):
    """公開側へ直接書かれた分（古い画面からの登録・決済・削除）を、非公開側へ取り込む。known = 最後に写した時にあった建玉の番号。"""
    a, b = {p.get("id"): p for p in priv.get("positions") or []}, {p.get("id"): p for p in pub.get("positions") or []}
    out = []
    for i, p in a.items():
        if i in b:
            out.append(b[i] if b[i].get("status") == "closed" and p.get("status", "open") == "open" else p)
        elif i not in known:
            out.append(p)                                # 非公開側だけにある新しい登録
    out += [p for i, p in b.items() if i not in a and i not in known]      # 公開側だけにある新しい登録
    return dict(priv, positions=out)


def open_store(root, store, state):
    """非公開の場所を使える形にする。戻り値は "ok" か "fail"。"""
    if state != "success" or not os.path.isdir(os.path.join(store, ".git")):
        return "fail"
    if mode(root) == "only":
        pub, prv = os.path.join(root, "data", "positions.json"), os.path.join(store, "positions.json")
        if read(prv) is None:
            return "fail"
        if (read(pub) or {}).get("positions"):           # 古い画面が公開側へ登録してしまった分は、移してから消す
            write(prv, merge_positions(read(prv), dict(read(pub), positions=read(pub)["positions"] + [
                p for p in read(prv).get("positions") or [] if p.get("id") not in {q.get("id") for q in read(pub)["positions"]}]), set()))
            write(pub, {"positions": []})
        return "ok"
    sync = read(os.path.join(store, SYNC)) or {}
    for n in FILES:
        pub, prv = os.path.join(root, "data", n), os.path.join(store, n)
        if not os.path.exists(pub):
            continue
        if not os.path.exists(prv):
            if n not in (sync.get("hash") or {}):        # 初回だけ写す（送り終えて消えた物を復活させない）
                shutil.copyfile(pub, prv)
        elif sync and digest(pub) != (sync.get("hash") or {}).get(n):      # 公開側へ直接書かれた
            if n == "positions.json" and read(pub):
                write(prv, merge_positions(read(prv) or {}, read(pub), set(sync.get("ids") or [])))
            elif n == "account.json" and ((read(pub) or {}).get("updated_at") or "") > ((read(prv) or {}).get("updated_at") or ""):
                shutil.copyfile(pub, prv)
    return "ok" if read(os.path.join(store, "positions.json")) is not None else "fail"


def mirror(root, store):
    """非公開側 → 公開側へ写す（mirror の間だけ）。"""
    for n in FILES:
        pub, prv = os.path.join(root, "data", n), os.path.join(store, n)
        if os.path.exists(prv):
            shutil.copyfile(prv, pub)
        elif os.path.exists(pub):
            os.remove(pub)
    write(os.path.join(store, SYNC), {"hash": {n: digest(os.path.join(root, "data", n)) for n in FILES},
                                      "ids": sorted(str(p.get("id")) for p in (read(os.path.join(store, "positions.json")) or {}).get("positions") or [])})


def git(store, *a, check=True):
    return subprocess.run(["git", "-C", store, *a], check=check, capture_output=True, text=True)


def push(store, tries=3):
    """変わった物だけ保存する。画面が同時に書いていたら、画面の方を優先する。"""
    git(store, "config", "user.name", "github-actions[bot]")
    git(store, "config", "user.email", "github-actions[bot]@users.noreply.github.com")
    git(store, "add", "-A")
    if git(store, "diff", "--staged", "--quiet", check=False).returncode == 0:
        return "変更なし"
    git(store, "commit", "-qm", "auto: update")
    br = git(store, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    for _ in range(tries):
        git(store, "fetch", "-q", "origin", br, check=False)
        if git(store, "rebase", "-X", "ours", f"origin/{br}", check=False).returncode:
            git(store, "rebase", "--abort", check=False)
            git(store, "reset", "-q", "--hard", f"origin/{br}")
            return "画面と重なったため今回は見送り"
        if git(store, "push", "-q", "origin", f"HEAD:{br}", check=False).returncode == 0:
            return "保存"
    return None


def main(cmd):
    store = os.path.join(ROOT, "private")
    if cmd == "open":
        st = open_store(ROOT, store, os.environ.get("CHECKOUT", ""))
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as f:
            f.write(f"PRIVATE_STATE={st}\nPRIVATE_DIR={store}\nPRIVATE_MODE={mode()}\n")
        print(f"[非公開の保管場所] {'使えます' if st == 'ok' else '開けません'}（{mode()}）")
    elif os.environ.get("PRIVATE_STATE") == "ok":
        if mode() == "mirror":
            mirror(ROOT, store)
        r = push(store)
        print(f"[非公開の保管場所] {r or '保存できませんでした'}")
        if r is None:
            print("::warning::非公開の保管場所へ保存できませんでした（次の回にやり直します）")


if __name__ == "__main__":
    main(sys.argv[1])
