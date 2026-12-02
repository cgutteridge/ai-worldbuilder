"""Check feature roof coverage against the finished plan, after all writers."""

from cellmath import N4


def closed_roof_gaps(cells: dict, roofs: dict, regions: dict, is_roof_block) -> list[dict]:
    """Find connected gaps at the intended membrane level of owned columns.

    Roof levels come from the geometry, never from the remaining solid blocks.
    A skylight or another solid replacement can close a roof; a carpet alone
    cannot. Region names include the gap's neighbours to identify roof joins.

    @param cells: finished ``{(x, y, z): state}`` plan
    @param roofs: ``{label: {(x, z): intended roof y}}`` inside each footprint
    @param regions: ``{(label, (x, z)): region name}``
    @param is_roof_block: predicate accepting a membrane or solid replacement
    @returns: gap records with size, bounding box and adjoining region names
    """
    gaps = []
    for label, roof in roofs.items():
        missing = {c for c, y in roof.items()
                   if not is_roof_block(cells.get((c[0], y, c[1])))}
        while missing:
            first = min(missing)
            missing.remove(first)
            component = [first]
            names = set()
            for x, z in component:
                names.add(regions.get((label, (x, z)), label))
                for dx, dz in N4:
                    neighbour = (x + dx, z + dz)
                    if neighbour in roof:
                        names.add(regions.get((label, neighbour), label))
                    if neighbour in missing:
                        missing.remove(neighbour)
                        component.append(neighbour)
            points = [(x, roof[(x, z)], z) for x, z in component]
            gaps.append({
                'size': len(points),
                'bounds': tuple(min(p[i] for p in points) for i in range(3))
                          + tuple(max(p[i] for p in points) for i in range(3)),
                'regions': sorted(names),
            })
    return gaps


def closed_roof_lines(gaps: list[dict]) -> list[str]:
    """Describe every gap's size, extent and adjoining regions for a dry run."""
    return [f'closed roof: gap {gap["size"]} column(s), bounds {gap["bounds"]}, '
            f'regions {", ".join(gap["regions"])}' for gap in gaps]


def guard_closed_roof(gaps: list[dict]) -> None:
    """Refuse a feature dry run or apply whose finished roof has a gap."""
    if gaps:
        raise SystemExit('closed-roof check failed:\n' + '\n'.join(closed_roof_lines(gaps)))
