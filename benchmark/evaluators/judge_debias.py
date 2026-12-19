import random


def orders(seed):
    ids=['X','Y']
    random.Random(seed).shuffle(ids)
    return [dict(zip('AB',ids)),dict(zip('AB',ids[::-1]))]


def resolve(rounds,order):
    if len(rounds)!=2 or any(not x for x in rounds):
        return 'incomplete'
    labels=[mapping.get(r['winner'],r['winner']) for r,mapping in zip(rounds,order)]
    if 'insufficient_evidence' in labels:
        return 'insufficient_evidence' if labels[0]==labels[1] else 'position_inconsistent'
    return labels[0] if labels[0]==labels[1] else 'position_inconsistent'
