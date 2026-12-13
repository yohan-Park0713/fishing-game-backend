from scripts import benchmark_backend as benchmark


def test_percentiles_are_nearest_rank_and_throughput_uses_wall_time():
    result = benchmark.summarize([100, *range(1, 100)], 200_000_000)
    assert result["calls"] == 100
    assert result["mean_ns"] == result["median_ns"] == 50.5
    assert (result["p95_ns"], result["p99_ns"], result["max_ns"]) == (95, 99, 100)
    assert result["local_calls_per_second"] == 500


def test_warmup_is_excluded_from_reported_samples():
    calls = []
    result = benchmark.measure(
        lambda: calls.append(1), warmup=3, iterations=4, repeats=2
    )
    assert len(calls) == 11
    assert result["calls"] == 8
    assert [row["calls"] for row in result["rounds"]] == [4, 4]


def test_sdk_benchmark_runs_with_expected_offline_paths():
    cases = benchmark.stub_cases(warmup=1, iterations=2, repeats=1)
    assert cases["stored_sale_result"]["db_calls_per_operation"] == {"GetItem": 1}
    assert cases["profile_one_inventory_page"]["db_calls_per_operation"] == {
        "GetItem": 2,
        "Query": 1,
    }
    assert cases["ranking_top_ten_one_page"]["db_calls_per_operation"] == {"Query": 1}
    assert all(result["calls"] == 2 for result in cases.values())
