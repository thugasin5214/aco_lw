from video_agent.bench import plan as P
from video_agent.bench.cases import load


def test_storyboard_metrics_spread_and_coverage():
    data = {
        "adaptation": {"scenes": [{"id": "s1", "lines": [{"who": "a", "line": "过江。"}]},
                                  {"id": "s2"}]},
        "storyboard": {"shots": [
            {"id": "sh01", "scene": "s1", "framing": "wide establishing", "camera": "static shot",
             "seconds": 6},
            {"id": "sh02", "scene": "s1", "framing": "medium close-up", "camera": "slow push in",
             "seconds": 5, "lines": [{"who": "a", "line": "过江。"}]},
            {"id": "sh03", "scene": "s1", "framing": "medium close-up, over his shoulder",
             "camera": "static", "seconds": 4},
        ]},
    }  # fmt: skip
    m = P.metrics(data, 60)
    assert m["shots"] == 3 and m["seconds"] == 15 and m["length_ratio"] == 0.25
    assert m["sizes"] == {"medium close-up": 2, "wide": 1}
    assert m["static_share"] == 0.67 and m["same_size_in_a_row_share"] == 0.5
    assert m["scenes_covered"] == "1/2" and m["lines_kept"] == "1/1"


def test_no_storyboard_is_reported():
    assert P.metrics({"storyboard": None}, 300) == {"shots": 0, "error": "no storyboard"}


def test_s14_is_a_plan_only_case():
    c = load("s14-long-story-storyboard")
    assert c.production and c.production.stop_at == "storyboard"
    assert c.production.workflow == "novel-to-series"


def test_keyframe_contact_sheets_and_identity_summary(tmp_path):
    from PIL import Image

    from video_agent.bench import plan as P

    def img(name, size):
        p = tmp_path / name
        Image.new("RGB", size, "gray").save(p)
        return str(p)

    arts = {
        "characters": [
            {"key": "a", "status": "current", "version": 1, "data": {"outputs": [{"path": img("a.png", (300, 600))}]}},
            {"key": "b", "status": "current", "version": 1, "data": {"outputs": [{"path": img("b.png", (300, 600))}]}},
        ],
        "keyframes": [
            {"key": "sh01", "status": "current", "version": 1, "data": {"outputs": [{"path": img("k1.png", (1280, 720))}]}},
            {"key": "sh02", "status": "rejected", "version": 2, "data": {"outputs": [{"path": img("k2.png", (1280, 720))}]}},
        ],
    }  # fmt: skip

    class Store:
        def artifacts(self, pid, stage):
            return arts.get(stage, [])

    plan = {"storyboard": {"shots": [
        {"id": "sh01", "cast": ["a", "b"], "ref": "characters/a", "framing": "two-shot", "frame": "x"},
        {"id": "sh02", "cast": ["a"], "ref": "locations/yard", "framing": "wide", "frame": "y"},
    ]}}  # fmt: skip
    sheets = P.contact_sheets(Store(), "p", plan, tmp_path / "kf")
    assert sheets["casting"] == "casting.jpg" and (tmp_path / "kf" / "casting.jpg").is_file()
    assert [s["shot"] for s in sheets["shots"]] == ["sh01"]  # sh02's only keyframe was rejected
    m = P.keyframe_metrics(plan, sheets)
    assert m["multi_cast_shots"] == 1 and m["people_without_reference"] == 1
    assert m["ref_is_location"] == 1 and m["keyframes_made"] == 1
    s = P.identity_summary([
        {"identity": {"a": "same"}, "people_expected": 1, "people_seen": 1, "framing_ok": True},
        {"identity": {"a": "same", "b": "different"}, "people_expected": 2, "people_seen": 3},
    ])  # fmt: skip
    assert s["single_character_shots"]["same"] == 1.0
    assert s["multi_character_shots"]["same"] == 0.5 and s["people_count_ok"] == 1


def test_s15_case_loads():
    from video_agent.bench.cases import load as load_case

    c = load_case("s15-ensemble-keyframes")
    assert c.production.stop_at == "keyframes" and c.production.workflow == "novel-to-film"


def test_source_lines_kept_counts_against_the_story_not_the_adaptation():
    from video_agent.bench import plan as P

    story = '她说："趴下。"他问：“你叫什么？”她答：“阿沅。”'
    plan = {"storyboard": {"shots": [{"lines": [{"who": "a", "line": "你叫什么？"}]},
                                     {"lines": [{"who": "b", "line": "阿沅。"}]}]}}  # fmt: skip
    assert P.source_lines(story) == ["趴下。", "你叫什么？", "阿沅。"]
    assert P.source_lines_kept(story, plan) == "2/3"


def test_chinese_framing_and_dialogue_field():
    from video_agent.bench import plan as P

    assert P._classify("中近景，平视，过肩", P.SIZES) == "medium close-up"
    assert P._classify("近景，平视", P.SIZES) == "close-up"
    assert P._classify("缓慢推近", P.MOVES) == "push in"
    plan = {"storyboard": {"shots": [{"dialogue": "下次写名字。"}]}}
    assert P.source_lines_kept('她说："下次写名字。"', plan) == "1/1"
