import numpy as np
import itertools as it

"""
def bin_search(list_, element_, index):
    return (bin_search(list_, element_, index // 2) if element_ < list_[index] else
              ([element_] + list_[index+1:] if element_ <= list_[index+1] else
               bin_search(list_[index+1:], element_, len(list_[index+1:]) // 2)))


def orderer(list__, ele):
    if not list__:
        return [ele]
    sorte = list__.copy()
    sorte.sort()
    d = len(sorte) // 2
    return bin_search(sorte, ele, d)


st = [3, 6, 0, 8, 4, 10, 4, 8, 6, 10]

print(orderer(st, 5))


st = [3, 6, 0, 8, 4, 10, 4, 8, 6, 10]
st.sort()
for i in st:
    print(i)



def g(d):
    for i in d:
        i["2"] = 5


f = [{"e": 3}, {"e": 3}, {"e": 3}, {"e": 3}, {"e": 3}]
g(f)
print(f)


hypotheses = [
    h for h in hypotheses
    if h["q_value"] <= 0.05
    and h["n_antecedent"] >= 5
]

ranked = sorted(
    hypotheses,
    key=lambda h: (
        -h["leverage"],
        -h["lift"],
        -h["confidence"],
        -h["support"],
        -h["n_joint"],
    )
)

com = it.combinations(a, 3)
print(len(list(com)))


a = np.array([1, 2, 3])
print(np.random.choice(a, min(4, len(a)), False))
"""


for i, j in zip(np.array([[1, 2, 3], [1, 2, 3], [1, 2, 3]]), np.array([2, 3, 4])):
    print(i, j)

print((np.array([2, 3, 4]) == np.array([2, 3, 4])).all())
