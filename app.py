"""
复习卡片 - 后端服务
把你出好的选择题变成 Duolingo 风格的刷题体验
"""
import sqlite3
import os
import re
import json
from datetime import datetime
from flask import Flask, request, jsonify, g, send_from_directory

app = Flask(__name__, static_folder="static", static_url_path="")

DATABASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "cards.db")


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    """初始化数据库，兼容旧表结构迁移"""
    os.makedirs(os.path.dirname(DATABASE), exist_ok=True)
    db = sqlite3.connect(DATABASE)

    db.executescript("""
        CREATE TABLE IF NOT EXISTS questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question_text TEXT NOT NULL,
            option_a TEXT NOT NULL,
            option_b TEXT NOT NULL,
            option_c TEXT NOT NULL,
            option_d TEXT NOT NULL,
            correct_answer TEXT NOT NULL CHECK(correct_answer IN ('A','B','C','D')),
            explanation TEXT DEFAULT '',
            source TEXT DEFAULT '',
            times_correct INTEGER DEFAULT 0,
            times_wrong INTEGER DEFAULT 0,
            deleted INTEGER DEFAULT 0,
            deleted_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS review_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question_id INTEGER NOT NULL REFERENCES questions(id),
            user_answer TEXT NOT NULL,
            is_correct BOOLEAN NOT NULL,
            reviewed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)

    # 兼容旧表：如果缺少 deleted 列则自动添加
    cols = [r[1] for r in db.execute("PRAGMA table_info(questions)").fetchall()]
    if "deleted" not in cols:
        db.execute("ALTER TABLE questions ADD COLUMN deleted INTEGER DEFAULT 0")
    if "deleted_at" not in cols:
        db.execute("ALTER TABLE questions ADD COLUMN deleted_at TIMESTAMP")

    db.commit()
    db.close()


# ──────────────────── 路由 ────────────────────


@app.route("/")
def index():
    return send_from_directory("static", "index.html")


# ═══════════════════ 题目 CRUD ═══════════════════


@app.route("/api/questions", methods=["GET"])
def list_questions():
    """获取所有未删除的题目"""
    db = get_db()
    rows = db.execute(
        "SELECT id, question_text, option_a, option_b, option_c, option_d, "
        "correct_answer, explanation, source, times_correct, times_wrong, deleted, created_at "
        "FROM questions WHERE deleted = 0 ORDER BY created_at DESC"
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/questions", methods=["POST"])
def create_question():
    """添加一道选择题"""
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "请求体不能为空"}), 400

    required = ["question_text", "option_a", "option_b", "option_c", "option_d", "correct_answer", "source"]
    for field in required:
        if field not in data or not str(data[field]).strip():
            return jsonify({"error": f"缺少必填字段: {field}"}), 400

    answer = data["correct_answer"].strip().upper()
    if answer not in ("A", "B", "C", "D"):
        return jsonify({"error": "correct_answer 必须是 A/B/C/D"}), 400

    db = get_db()
    cursor = db.execute(
        "INSERT INTO questions (question_text, option_a, option_b, option_c, option_d, "
        "correct_answer, explanation, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            data["question_text"].strip(),
            data["option_a"].strip(),
            data["option_b"].strip(),
            data["option_c"].strip(),
            data["option_d"].strip(),
            answer,
            data.get("explanation", "").strip(),
            data.get("source", "").strip(),
        ),
    )
    db.commit()
    return jsonify({"id": cursor.lastrowid, "message": "题目添加成功"}), 201


@app.route("/api/questions/batch", methods=["POST"])
def batch_create_questions():
    """批量添加题目"""
    data = request.get_json(silent=True)
    if not data or not isinstance(data, list):
        return jsonify({"error": "请求体必须是一个题目数组"}), 400
    if len(data) > 100:
        return jsonify({"error": "单次最多添加 100 道题"}), 400

    db = get_db()
    added, errors = 0, []
    for i, item in enumerate(data):
        required = ["question_text", "option_a", "option_b", "option_c", "option_d", "correct_answer", "source"]
        missing = [f for f in required if f not in item or not str(item[f]).strip()]
        if missing:
            errors.append(f"第{i+1}题缺少: {', '.join(missing)}")
            continue
        answer = item["correct_answer"].strip().upper()
        if answer not in ("A", "B", "C", "D"):
            errors.append(f"第{i+1}题 correct_answer 无效: {answer}")
            continue
        db.execute(
            "INSERT INTO questions (question_text, option_a, option_b, option_c, option_d, "
            "correct_answer, explanation, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item["question_text"].strip(),
                item["option_a"].strip(),
                item["option_b"].strip(),
                item["option_c"].strip(),
                item["option_d"].strip(),
                answer,
                item.get("explanation", "").strip(),
                item.get("source", "").strip(),
            ),
        )
        added += 1
    db.commit()
    return jsonify({"added": added, "errors": errors, "message": f"成功添加 {added} 道题"})


# ────────── 软删除 / 恢复 / 永久删除 ──────────


@app.route("/api/questions/<int:qid>", methods=["DELETE"])
def delete_question(qid):
    """软删除：移入回收站"""
    db = get_db()
    db.execute(
        "UPDATE questions SET deleted = 1, deleted_at = ? WHERE id = ? AND deleted = 0",
        (datetime.now().isoformat(), qid),
    )
    db.commit()
    return jsonify({"message": "已移入回收站"})


@app.route("/api/questions/<int:qid>/restore", methods=["PUT"])
def restore_question(qid):
    """从回收站恢复"""
    db = get_db()
    db.execute(
        "UPDATE questions SET deleted = 0, deleted_at = NULL WHERE id = ? AND deleted = 1",
        (qid,),
    )
    db.commit()
    return jsonify({"message": "已恢复"})


@app.route("/api/questions/<int:qid>/permanent", methods=["DELETE"])
def permanent_delete_question(qid):
    """永久删除（从回收站彻底删除）"""
    db = get_db()
    db.execute("DELETE FROM questions WHERE id = ? AND deleted = 1", (qid,))
    db.execute("DELETE FROM review_sessions WHERE question_id = ?", (qid,))
    db.commit()
    return jsonify({"message": "已永久删除"})


@app.route("/api/questions/trash", methods=["GET"])
def list_trash():
    """查看回收站"""
    db = get_db()
    rows = db.execute(
        "SELECT id, question_text, option_a, option_b, option_c, option_d, "
        "correct_answer, explanation, source, times_correct, times_wrong, deleted_at "
        "FROM questions WHERE deleted = 1 ORDER BY deleted_at DESC"
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/questions/empty-trash", methods=["DELETE"])
def empty_trash():
    """清空回收站（永久删除所有回收站题目）"""
    db = get_db()
    db.execute("DELETE FROM review_sessions WHERE question_id IN (SELECT id FROM questions WHERE deleted = 1)")
    db.execute("DELETE FROM questions WHERE deleted = 1")
    db.commit()
    return jsonify({"message": "回收站已清空"})


@app.route("/api/questions/restore-all", methods=["PUT"])
def restore_all():
    """一键恢复回收站所有题目"""
    db = get_db()
    db.execute("UPDATE questions SET deleted = 0, deleted_at = NULL WHERE deleted = 1")
    db.commit()
    return jsonify({"message": "已全部恢复"})


@app.route("/api/questions/restore-by-source", methods=["PUT"])
def restore_by_source():
    """按来源恢复回收站题目"""
    data = request.get_json(silent=True) or {}
    source = data.get("source", "").strip()
    if not source:
        return jsonify({"error": "请提供 source 参数"}), 400
    db = get_db()
    db.execute(
        "UPDATE questions SET deleted = 0, deleted_at = NULL WHERE deleted = 1 AND source = ?",
        (source,),
    )
    db.commit()
    return jsonify({"message": f"「{source}」已恢复"})


@app.route("/api/questions/clear-by-source", methods=["DELETE"])
def clear_by_source():
    """按来源/章节清除题目（软删除）"""
    data = request.get_json(silent=True) or {}
    source = data.get("source", "").strip()
    if not source:
        return jsonify({"error": "请提供 source 参数"}), 400
    db = get_db()
    now = datetime.now().isoformat()
    db.execute(
        "UPDATE questions SET deleted = 1, deleted_at = ? WHERE source = ? AND deleted = 0",
        (now, source),
    )
    db.commit()
    return jsonify({"message": f"「{source}」章节的题目已移入回收站"})


@app.route("/api/questions/clear-all", methods=["DELETE"])
def clear_all_questions():
    """一键清除所有题目（软删除，可恢复）"""
    db = get_db()
    now = datetime.now().isoformat()
    db.execute("UPDATE questions SET deleted = 1, deleted_at = ? WHERE deleted = 0", (now,))
    db.commit()
    return jsonify({"message": "所有题目已移入回收站"})


# ────────── 文本解析 ──────────


@app.route("/api/questions/parse-text", methods=["POST"])
def parse_questions_text():
    """解析自然文本格式的选择题"""
    data = request.get_json(silent=True)
    if not data or "text" not in data:
        return jsonify({"error": "请提供 text 字段"}), 400

    raw_text = data["text"].strip()
    if not raw_text:
        return jsonify({"error": "文本内容为空"}), 400

    source = data.get("source", "").strip()
    if not source:
        return jsonify({"error": "请填写「来源/章节」字段，不能为空"}), 400

    blocks = re.split(r"\n\s*\n", raw_text)
    questions, parse_errors = [], []

    option_re = re.compile(r"^([A-Da-d])\s*[.、．)）]\s*(.+)$")
    answer_re = re.compile(r"^答案\s*[：:]\s*([A-Da-d])\s*[.、．)）]?\s*$")

    for bi, block in enumerate(blocks):
        block = block.strip()
        if not block:
            continue

        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]

        # 智能切分：按「答案：X」边界把混合题目拆开
        sub_blocks = []
        current = []
        for ln in lines:
            current.append(ln)
            if answer_re.match(ln):
                sub_blocks.append(current)
                current = []
        if current:
            sub_blocks.append(current)

        for sbi, s_lines in enumerate(sub_blocks):
            if len(s_lines) < 5:
                parse_errors.append(f"第{bi+1}块: 行数不足")
                continue

            question_text, options, answer = "", {"A": "", "B": "", "C": "", "D": ""}, ""

            for line in s_lines:
                ans_m = answer_re.match(line)
                if ans_m:
                    answer = ans_m.group(1).upper()
                    continue
                opt_m = option_re.match(line)
                if opt_m:
                    options[opt_m.group(1).upper()] = opt_m.group(2).strip()
                    continue
                question_text = (question_text + "\n" + line) if question_text else line

            if not question_text:
                parse_errors.append(f"第{bi+1}块: 未找到题干")
                continue
            if not answer:
                parse_errors.append(f"第{bi+1}块: 未找到「答案：X」")
                continue
            missing_opts = [k for k, v in options.items() if not v]
            if missing_opts:
                parse_errors.append(f"第{bi+1}块: 缺少选项 {', '.join(missing_opts)}")
                continue

            questions.append({
                "question_text": question_text,
                "option_a": options["A"], "option_b": options["B"],
                "option_c": options["C"], "option_d": options["D"],
                "correct_answer": answer, "source": source,
            })

    if len(questions) > 100:
        return jsonify({"error": f"单次最多解析 100 道题，当前 {len(questions)} 道"}), 400

    db = get_db()
    added = 0
    for q in questions:
        db.execute(
            "INSERT INTO questions (question_text, option_a, option_b, option_c, option_d, "
            "correct_answer, explanation, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (q["question_text"], q["option_a"], q["option_b"], q["option_c"],
             q["option_d"], q["correct_answer"], "", q["source"]),
        )
        added += 1
    db.commit()

    return jsonify({
        "added": added, "total_parsed": len(questions),
        "parse_errors": parse_errors,
        "message": f"成功导入 {added} 道题" + (f"，{len(parse_errors)} 条失败" if parse_errors else ""),
    })


# ────────── 刷题 ──────────


@app.route("/api/review-session", methods=["POST"])
def start_review():
    """开始一轮刷题（只返回未删除的题目）"""
    data = request.get_json(silent=True) or {}
    source = data.get("source", "").strip()
    limit = data.get("limit", 20)

    db = get_db()
    if source:
        rows = db.execute(
            "SELECT id, question_text, option_a, option_b, option_c, option_d, "
            "explanation, source FROM questions WHERE deleted = 0 AND source = ? "
            "ORDER BY RANDOM() LIMIT ?", (source, limit),
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT id, question_text, option_a, option_b, option_c, option_d, "
            "explanation, source FROM questions WHERE deleted = 0 ORDER BY RANDOM() LIMIT ?",
            (limit,),
        ).fetchall()

    questions = [dict(r) for r in rows]
    for q in questions:
        q.pop("correct_answer", None)
    return jsonify({"questions": questions, "total": len(questions)})


@app.route("/api/questions/<int:qid>/answer", methods=["POST"])
def submit_answer(qid):
    """提交答案"""
    data = request.get_json(silent=True)
    if not data or "answer" not in data:
        return jsonify({"error": "请提供 answer 字段"}), 400

    user_answer = data["answer"].strip().upper()
    if user_answer not in ("A", "B", "C", "D"):
        return jsonify({"error": "answer 必须是 A/B/C/D"}), 400

    db = get_db()
    row = db.execute(
        "SELECT id, correct_answer, explanation FROM questions WHERE id = ? AND deleted = 0",
        (qid,),
    ).fetchone()
    if not row:
        return jsonify({"error": "题目不存在"}), 404

    is_correct = user_answer == row["correct_answer"]
    if is_correct:
        db.execute("UPDATE questions SET times_correct = times_correct + 1 WHERE id = ?", (qid,))
    else:
        db.execute("UPDATE questions SET times_wrong = times_wrong + 1 WHERE id = ?", (qid,))
    db.execute(
        "INSERT INTO review_sessions (question_id, user_answer, is_correct) VALUES (?, ?, ?)",
        (qid, user_answer, is_correct),
    )
    db.commit()
    return jsonify({
        "is_correct": is_correct,
        "correct_answer": row["correct_answer"],
        "explanation": row["explanation"],
    })


# ────────── 错题本 ──────────


@app.route("/api/questions/wrong", methods=["GET"])
def list_wrong_questions():
    """
    获取错题列表：所有至少答错一次的题目（去重），
    按最近答错时间排序，最新的在前。
    可选 ?source=xxx 按章节筛选。
    """
    db = get_db()
    source = request.args.get("source", "").strip()

    if source:
        rows = db.execute(
            "SELECT DISTINCT q.id, q.question_text, q.option_a, q.option_b, "
            "q.option_c, q.option_d, q.explanation, q.source, "
            "q.times_correct, q.times_wrong, "
            "(SELECT MAX(rs.reviewed_at) FROM review_sessions rs "
            " WHERE rs.question_id = q.id AND rs.is_correct = 0) as last_wrong "
            "FROM questions q "
            "INNER JOIN review_sessions rs ON q.id = rs.question_id AND rs.is_correct = 0 "
            "WHERE q.deleted = 0 AND q.source = ? "
            "ORDER BY last_wrong DESC",
            (source,),
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT DISTINCT q.id, q.question_text, q.option_a, q.option_b, "
            "q.option_c, q.option_d, q.explanation, q.source, "
            "q.times_correct, q.times_wrong, "
            "(SELECT MAX(rs.reviewed_at) FROM review_sessions rs "
            " WHERE rs.question_id = q.id AND rs.is_correct = 0) as last_wrong "
            "FROM questions q "
            "INNER JOIN review_sessions rs ON q.id = rs.question_id AND rs.is_correct = 0 "
            "WHERE q.deleted = 0 "
            "ORDER BY last_wrong DESC",
        ).fetchall()

    questions = []
    for r in rows:
        q = dict(r)
        total = (q["times_correct"] or 0) + (q["times_wrong"] or 0)
        q["accuracy"] = round(q["times_correct"] / total * 100, 1) if total > 0 else 0
        questions.append(q)

    return jsonify(questions)


@app.route("/api/questions/wrong/start", methods=["POST"])
def start_wrong_review():
    """开始错题重刷：返回错题用于答题（不包含正确答案）"""
    data = request.get_json(silent=True) or {}
    source = data.get("source", "").strip()
    limit = data.get("limit", 30)

    db = get_db()
    if source:
        rows = db.execute(
            "SELECT DISTINCT q.id, q.question_text, q.option_a, q.option_b, "
            "q.option_c, q.option_d, q.explanation, q.source "
            "FROM questions q "
            "INNER JOIN review_sessions rs ON q.id = rs.question_id AND rs.is_correct = 0 "
            "WHERE q.deleted = 0 AND q.source = ? "
            "ORDER BY RANDOM() LIMIT ?",
            (source, limit),
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT DISTINCT q.id, q.question_text, q.option_a, q.option_b, "
            "q.option_c, q.option_d, q.explanation, q.source "
            "FROM questions q "
            "INNER JOIN review_sessions rs ON q.id = rs.question_id AND rs.is_correct = 0 "
            "WHERE q.deleted = 0 "
            "ORDER BY RANDOM() LIMIT ?",
            (limit,),
        ).fetchall()

    questions = [dict(r) for r in rows]
    for q in questions:
        q.pop("correct_answer", None)
    return jsonify({"questions": questions, "total": len(questions)})


# ────────── 统计 ──────────


@app.route("/api/stats", methods=["GET"])
def get_stats():
    """获取学习统计（只统计未删除的题目）"""
    db = get_db()
    total = db.execute("SELECT COUNT(*) as n FROM questions WHERE deleted = 0").fetchone()["n"]
    total_correct = db.execute(
        "SELECT COALESCE(SUM(times_correct), 0) as n FROM questions WHERE deleted = 0"
    ).fetchone()["n"]
    total_wrong = db.execute(
        "SELECT COALESCE(SUM(times_wrong), 0) as n FROM questions WHERE deleted = 0"
    ).fetchone()["n"]
    total_answers = total_correct + total_wrong

    today = datetime.now().strftime("%Y-%m-%d")
    today_answers = db.execute(
        "SELECT COUNT(*) as n FROM review_sessions WHERE DATE(reviewed_at) = ?", (today,)
    ).fetchone()["n"]
    today_correct = db.execute(
        "SELECT COUNT(*) as n FROM review_sessions WHERE DATE(reviewed_at) = ? AND is_correct = 1",
        (today,),
    ).fetchone()["n"]

    sources = db.execute(
        "SELECT source, COUNT(*) as count FROM questions WHERE deleted = 0 AND source != '' "
        "GROUP BY source"
    ).fetchall()

    trash_count = db.execute(
        "SELECT COUNT(*) as n FROM questions WHERE deleted = 1"
    ).fetchone()["n"]

    return jsonify({
        "total_questions": total,
        "total_answers": total_answers,
        "total_correct": total_correct,
        "total_wrong": total_wrong,
        "accuracy": round(total_correct / total_answers * 100, 1) if total_answers > 0 else 0,
        "today_answers": today_answers,
        "today_correct": today_correct,
        "sources": [dict(r) for r in sources],
        "trash_count": trash_count,
    })


# ────────── 启动 ──────────

if __name__ == "__main__":
    init_db()
    port = 5050
    # 获取本机局域网 IP
    import socket
    local_ip = "localhost"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except:
        pass
    print("📚 复习卡片 启动成功！")
    print(f"   电脑访问 → http://localhost:{port}")
    print(f"   手机访问 → http://{local_ip}:{port}")
    print("   （确保手机和电脑在同一个 WiFi 下）")
    app.run(debug=True, host="0.0.0.0", port=port)
