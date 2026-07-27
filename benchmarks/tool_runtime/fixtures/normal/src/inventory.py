def total_cost(lines: list[dict[str, float | int]]) -> float:
    return round(sum(float(line["price"]) for line in lines), 2)
