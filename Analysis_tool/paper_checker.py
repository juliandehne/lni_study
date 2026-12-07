import numpy as np
import pandas as pd
from categories import *


def dict_listifier(csv):
    ids = np.array(csv["id"])
    final_category = np.array(csv["final_category"])

    dic = {}
    for index_, id_ in enumerate(ids):
        if id_ in dic:
            dic[id_].append(final_category[index_])
        else:
            dic[id_] = [final_category[index_]]

    return dic


J_dict_list, L_dict_list = (
    dict_listifier(pd.read_csv("Codings/J_coding")), dict_listifier(pd.read_csv("Codings/L_coding")))

J_bad_bois, L_bad_bois = [], []
for key in J_dict_list.keys():
    if key in L_dict_list and J_dict_list[key][0] == L_dict_list[key][0] == '1':

        J, L = True, True
        for i in range(5):

            if (not set(J_dict_list[key][i+1].split(";")) <= set(Q[i+1])) and J:
                print(set(J_dict_list[key][i+1].split(";")))
                print(set(Q[i+1]))
                input()

                J_bad_bois.append((key, i+2, J_dict_list[key][i+1]))
                J = False

            if (not set(L_dict_list[key][i+1].split(";")) <= set(Q[i+1])) and L:
                L_bad_bois.append((key, i+2, L_dict_list[key][i+1]))
                L = False

print(f"(Julian) (Paper mit Verstoss, Zeile der Subcategorie, Verstoß): {J_bad_bois}")
print(f"(Lukka) (Paper mit Verstoss, Zeile der Subcategorie, Verstoß): {L_bad_bois}")
