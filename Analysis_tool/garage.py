"""
def pieces(arr1, arr2):
    arr1_isRSE_ = np.array([obj for obj in arr1 if len(obj)==1])
    arr2_isRSE_ = np.array([obj for obj in arr2 if len(obj)==1])

    len__ = min(len(arr1_isRSE_), len(arr2_isRSE_))
    corroboration = ((arr1_isRSE_[:len__] == arr2_isRSE_[:len__])
                     == (arr1_isRSE_[:len__] == np.full(len__, '1')))

    categories1_ = np.array([[None] for _ in range(5)])
    categories2_ = np.array([[None] for _ in range(5)])

    for (index__, obj) in enumerate(corroboration):
        if obj:
            categories1_ = categorizer(arr1, index__, categories1_)
            categories2_ = categorizer(arr2, index__, categories2_)

    return len__, arr1_isRSE_, categories1_, arr2_isRSE_, categories2_

def index_nth_instance_obj(arr, n, obj):
    count = 0
    for index_, entry in enumerate(arr):
        if entry == obj:
            count += 1
        if count == n:
            return index_
    return -1

def categorizer(arr, i, categories):
    dex = index_nth_instance_obj(arr, i + 1, '1')
    if categories[0][0] is None:
        for j in range(5):
            categories[j][0] = arr[dex + j + 1]
        return categories

    return np.append(categories, np.array([[arr[dex + j + 1]] for j in range(5)]), axis=1)


def jaccard(A, B):
    diff = set(A).symmetric_difference(set(B))
    union = set(A).union(set(B))
    return len(diff)/len(union)


for i in range(10):
    print(i)
    if i == 5:
        break
    print(i)


with open(f"Reports/report_{run}.txt", "w", encoding="utf-8") as report:
    report.write(f"Name der Publikation: {paper_path.stem} \n"
                 f"Bewertende KI: {name.replace(".gguf", "")} \n\n")

corroboration, tracker, J_bin, L_bin = list_dictifier(Q), 0, [], []
for measure in ["disjoint", "subset", "jaccard", "relative_subset"]:

    count, Do_s = [1 for _ in range(6)], [0 for _ in range(6)]
    for key in J_dict_list.keys():
        if key in L_dict_list:

            Do_s[0] = mean_update(Do_s[0], (1 if J_dict_list[key][0] != L_dict_list[key][0] else 0), count[0])
            count[0] += 1

            if J_dict_list[key][0] == L_dict_list[key][0] == '1':

                Do_s[1] = mean_update(Do_s[1], (1 if J_dict_list[key][1] != L_dict_list[key][1] else 0), count[1])
                count[1] += 1

                if measure == "disjoint":
                    tracker += 1

                    J_buffer, L_buffer = [], []
                    for sub_section in Q[0]:
                        if sub_section in {J_dict_list[key][1]}.intersection({L_dict_list[key][1]}) or \
                                not sub_section in {J_dict_list[key][1]}.union({L_dict_list[key][1]}):
                            corroboration[0][sub_section] += 1

                        J_buffer.append(1 if sub_section == J_dict_list[key][1] else 0)
                        L_buffer.append(1 if sub_section == L_dict_list[key][1] else 0)

                    if correlation_check == 1:
                        J_bin.append(J_buffer)
                        L_bin.append(L_buffer)

                for index, (J_entry, L_entry) in enumerate(zip(J_dict_list[key][2:], L_dict_list[key][2:])):
                    Do_s[index + 2] = mean_update(Do_s[index + 2],
                                                  distance_measure(J_entry.split(';'), L_entry.split(';'),
                                                                   measure, len(Q[index + 1])),
                                                  count[index + 2])
                    count[index + 2] += 1

                    if measure == "disjoint":

                        J_buffer, L_buffer = [], []
                        for sub_section in Q[index + 1]:
                            if sub_section in set(J_entry.split(';')).intersection(set(L_entry.split(';'))) or \
                                    not sub_section in set(J_entry.split(';')).union(set(L_entry.split(';'))):
                                corroboration[index + 1][sub_section] += 1

                            J_buffer.append(1 if sub_section in set(J_entry.split(';')) else 0)
                            L_buffer.append(1 if sub_section in set(L_entry.split(';')) else 0)

                        if correlation_check == index + 2:
                            J_bin.append(J_buffer)
                            L_bin.append(L_buffer)

    print(f"\nMeasure used: {measure} \n"
          f"Subcategory_1: K_alpha = {alpha_formula(Do_s[0], default_exp_dist(cat_size[0]))} \n"
          f"Subcategory_3: K_alpha = {alpha_formula(Do_s[2], expected_distance(cat_size[2], measure))} \n"


def matrix_visualiser(matrix, labels, x_label="Coder B",
                      y_label="Coder A", name_size=3, cut_off=0.09,
                      min_val=0, max_val=1, title="Cross-coder selection probability heatmap",
                      bar_title="Phi correlation"):

    labels = [label[:name_size] for label in labels]

    fig, ax = plt.subplots(figsize=(8, 7))

    im = ax.imshow(matrix, vmin=min_val, vmax=max_val)
    cbar = plt.colorbar(im, ax=ax)
    cbar.set_label(bar_title)

    ax.set_xticks(range(len(labels)))
    ax.set_yticks(range(len(labels)))
    ax.set_xticklabels(labels, rotation=45, ha="right")
    ax.set_yticklabels(labels)

    ax.set_xlabel(x_label)
    ax.set_ylabel(y_label)
    ax.set_title(title)

    for i in range(matrix.shape[0]):
        for
    j in range(matrix.shape[1]):
    value = matrix[i, j]

    co = True
    if np.isnan(value):
        text = "NaN"
    color = "black"
    else:
    text = f"{value:.2f}"
    color = "white" if abs(value) > 0.5 else "black"
    co = abs(value) > cut_off

    if co:
        ax.text(j, i, text, ha="center", va="center", color=color)

    plt.tight_layout()
    plt.show()

    d[key_][key][index]
"""