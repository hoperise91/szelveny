from szelveny.sister import find_links


def road(*coords):
    return {"segments": [[0, 1, "official", list(coords)]]}


INDEX = [  # key, ref, county, category, route, bbox
    ["42", "42", None, "F", "", [21.5, 47.1, 21.9, 47.2]],
    ["4814", "4814", None, "OK", "", [22.0, 47.5, 22.1, 47.6]],
]
FILES = {"42": road([21.55, 47.15], [21.80, 47.16]), "4814": road([22.05, 47.55], [22.09, 47.58])}


def test_continuing_road_found():
    ends = [(1, 643.2, 21.8001, 47.1601)]  # DN1 at Borș, 10 m from road 42's end
    (link,) = find_links(ends, INDEX, FILES.get)
    assert link[:4] == (1, 643.2, "42", "42") and link[5] < 20


def test_far_end_not_linked():
    ends = [(2, 5.6, 21.81, 47.165)]  # ~1 km away: a different road
    assert find_links(ends, INDEX, FILES.get) == []


def test_sister_file_missing():
    assert find_links([(1, 1.0, 21.8, 47.16)], INDEX, lambda k: None) == []


def test_one_link_per_sister_road():
    ends = [(3, 7.58, 21.8001, 47.1601), (3, 7.91, 21.8, 47.16)]
    assert len(find_links(ends, INDEX, FILES.get)) == 1
