arXiv:2110.09116v1  [cs.SD]  18 Oct 2021
REAL ADDITIVE MARGIN SOFTMAX FOR SPEAKER VERIFICATION
Lantian Li, Ruiqian Nai, Dong Wang*
Center for Speech and Language Technologies, BNRist, Tsinghua University, China
ABSTRACT
The additive margin softmax (AM-Softmax) loss has
delivered remarkable performance in speaker veriﬁcation.
A supposed behavior of AM-Softmax is that it can shrink
within-class variation by putting emphasis on target logits,
which in turn improves margin between target and non-target
classes.
In this paper, we conduct a careful analysis on
the behavior of AM-Softmax loss, and show that this loss
does not implement real max-margin training.
Based on
this observation, we present a Real AM-Softmax loss which
involves a true margin function in the softmax training. Ex-
periments conducted on VoxCeleb1, SITW and CNCeleb
demonstrated that the corrected AM-Softmax loss consis-
tently outperforms the original one.
The code has been
released at https://gitlab.com/csltstu/sunine.
Index Terms— speaker veriﬁcation, additive margin soft-
max, max-margin metric learning
1. INTRODUCTION
A key concept of modern speaker veriﬁcation techniques is to
embed a variable-length speech utterance into a ﬁxed-length
dense vector, usually called speaker embedding. By utiliz-
ing the strength of deep neural nets (DNNs) in learning task-
oriented features, this embedding process collects speaker-
related information and eliminates other nuances, leading to
highly discriminative representations for speaker traits.
Early research borrows the experience from speech recog-
nition and employs the classiﬁcation framework that employs
softmax as the activation and cross-entropy as the training
objective [1].
By this so-called softmax training, vectors
of utterances from the same speaker are put together and
those from different speakers are repulsed from each other.
Theoretically, this objective is optimal for discriminating the
speakers in the training set, but the performance on unseen
speakers is not guaranteed. Unfortunately, speaker veriﬁca-
tion is an open-set problem in nature, and handling novel
speakers is a primary request.
This work was supported by the National Natural Science Foundation of
China under Grants No.61633013 and No.62171250, and also the Tsinghua-
SPD Bank Joint Research Center for Digital Finance Technologies. Dong
Wang is the corresponding author (wangdong99@mails.tsinghua.edu.cn).
A wealth of research has been conducted to tackle this
problem. One direction is to learn a metric space for speak-
ers [2], by either pair-based distance [3], triplet-based dis-
tance [4, 5], or group-based distance [6, 7, 8].
This met-
ric learning offers an elegant solution for the open-set prob-
lem. However, the training requires large amounts of pairs
or triples, which are not easy to design [9]. Moreover, the
training signal produced by pairs or triplets is local and weak,
leading to ineffective training [10, 11].
Due to the problems associated with metric learning,
many studies stick on softmax training, but try to remedy its
potential weakness on unknown speakers. The ﬁrst approach
is to involve additional regularization to reduce the within-
speaker variation, for example via the central loss [12, 13],
ring loss [14] or Gaussian constraint [15]. Another approach
is to employ various normalization methods to enforce the
speaker vectors following some desired distributions, in par-
ticular Gaussian. This can be conducted either globally or
class-dependently. The former is represented by the famous
length normalization [16] and the latter is represented by the
deep normalization model based on normalization ﬂows [17].
Perhaps the most prominent approach is the various max-
margin softmax training methods. Max-margin training aims
to maximize the discrepancy between target pair distance
and non-target pair distance, and has been extensively used
in metric learning, e.g., [4, 10]. This idea was adopted to
improve softmax training, leading to various max-margin
softmax loss, including Additive Margin Softmax (AM-
Softmax) [18, 19] and Additive Angular Margin Softmax
(AAM-Softmax) [20].
The intuition of these max-margin
losses is to make intra-class attraction a more tough task than
inter-class repulsion, so that the target class and non-target
class are better separated. In the setting of softmax train-
ing, this means that the difference between target logits and
non-target logits should be maximized.
Although the effectiveness has been widely demonstrated,
we will show in this paper that these max-margin softmax
losses do not implement a true margin on target and non-target
logits. Speciﬁcally, margin, according to the canonical deﬁ-
nition, is not only the distance of two classes, but the region
where the loss is incurred [21]. In metric learning based on
triplets, this is often formulated by the following form [4, 5]:
Lmargin = max(0, dp −dn + m)
(1)


where dp and dn represent the distance of positive and nega-
tive pairs, respective, and m is the margin. According to this
deﬁnition, the loss is incurred only by hard negative pairs, i.e.,
negative pairs that are similar to positive pairs. The margin
deﬁned in the max-margin losses mentioned above ignores
the max operation, so does not hold such property.
In this study, we propose a simple modiﬁcation to AM-
Softmax to enforce the true max-margin training. With this
change, the non-target logits will not contribute loss if it has
been much less than the target logit, so that the model will
save the parameters to handle other harder non-target logits.
We choose AM-Softmax to conduct the analysis because its
form is simple and has obtained good performance in litera-
ture and our own experiments, though the analysis can be sim-
ilarly conducted on AAM-Softmax and other margin-based
softmax losses.
2. METHODS
In this section, we ﬁrstly revisit the AM-Softmax loss and dis-
cuss its properties and potential limitation, which is followed
by the presentation of our Real AM-Softmax.
2.1. AM-Softmax
As a classiﬁcation loss for training the speaker discriminative
DNNs, the additive margin Softmax (AM-Softmax) loss [19]
can be formulated as:
LAM-Softmax = −1
N
N
X
i=1
log
es(cos(θyi,i)−m)
es(cos(θyi,i)−m) + P
j̸=yi es(cos(θj,i))
(2)
where N is the batch size, m denotes the additive margin, s is
the scaling factor for training stability. i indexes the training
samples, and yi is the label of the i-th sample. θj,i is the angle
between the vector of the i-th sample xi and the representative
vector of class j denoted by wj, therefore:
cos(θj,i) =
xT
i wj
||xi|| ||wj||
(3)
When implemented by DNN, xi can be read from the ac-
tivation of the penultimate hidden layer (before the last afﬁne
transform) and the weights linked to the j-th output unit can
be regarded as wj. Usually both xi and wj are constrained to
be unit-length vectors, so that the cosine distance is computed
by simply dot product and implemented as matrix multiplica-
tion. In this case, cos(θj,i) is just the logit (i.e., activation
before softmax) on the j-th output unit aroused by the i-th
sample.
2.2. Margin factor does not boost margin
Intuitively, due to the margin factor m, the AM-softmax en-
larges the margin between target logits and non-target logits,
hence leading to a more discriminative model. The reasoning
is as follows: in order to get the same loss as the standard
softmax, the target logit in AM-Softmax must get higher su-
periority compared to non-target logits. However, a careful
analysis shows this is not exactly the case.
We ﬁrst make a simple reformulation to the AM-softmax
loss as follows:
LAM-Softmax
=
1
N
N
X
i=1
log
es(cos(θyi,i)−m) + P
j̸=yi es(cos(θj,i))
es(cos(θyi,i)−m)
=
1
N
N
X
i=1
log

1 +
X
j̸=yi
e−s(cos(θyi,i)−cos(θj,i)−m)	
(4)
The exponential part of the second term is the most interest-
ing, and it shows that to reduce the loss, the model should
enlarge the difference between the target logits and the non-
target logits. This will indeed improve the margin; however,
this is not the unique property of AM-Softmax, as the stan-
dard softmax can be reformulated in the same way and the
margin is maximized without difference.1
Particularly, it seems that the margin factor m is not really
related to the margin between the target logits and non-target
logits, and setting a larger m will not enforce a larger margin,
as it is supposed to do. This can be seen clearly by writing the
loss in the following form:
LAM-Softmax = 1
N
N
X
i=1
log

1 + esm X
j̸=yi
e−s(cos(θyi,i)−cos(θj,i))	
(5)
It shows that the contribution of m may change the shape of
the loss landscape, but not its form. In particular, it is not di-
rectly related to the margin between the target and non-target
logits, as deﬁned by cos(θyi,i) −cos(θj,i).
To make it more clear, let us divide the training data into
an easy set and a hard set. We shall also set s = 1 to ex-
pose the contribution of the margin factor m.2 Our analysis
starts from m = 0, the special case of the standard softmax.
For the samples in the easy set, the target logit dominates the
denominator in Eq.(2), and we have:
e(cos(θyi,i)−m)
e(cos(θyi,i)−m) + P
j̸=yi e(cos(θj,i)) ≈1
(6)
1Note that setting s = 1 and m = 0 in Eq.(4), we can recover the
standard softmax.
2Note this will not limit our discussion as m only appears in the factor
esm. Since s and m are two free parameters, we can always deﬁne a new m
to absorb s.


This leads to:
1 + em X
j̸=yi
e−(cos(θyi,i)−cos(θj,i)) ≈1
(7)
The loss associated with this sample can be approximated by:
log

1 + em P
j̸=yi e−(cos(θyi,i)−cos(θj,i))	
≈
em P
j̸=yi e−(cos(θyi,i)−cos(θj,i))
(8)
This means when m is increased from 0, the contribution of
easy samples will be emphasized.
For samples in the hard set, the target logit is weak, so we
have:
e(cos(θyi,i)−m)
e(cos(θyi,i)−m) + P
j̸=yi es(cos(θj,i)) ≪1
(9)
This means:
1 + em X
j̸=yi
e−(cos(θyi,i)−cos(θj,i)) ≫1
(10)
Then the loss associated with this sample is approximated as
follows:
log

1 + em P
j̸=yi e−(cos(θyi,i)−cos(θj,i))	
≈
m + log P
j̸=yi e−(cos(θyi,i)−cos(θj,i))
(11)
This form means that setting any m will not change the opti-
mum.
Overall, setting a large m has the effect of boosting the
contribution of easy samples, while keeping hard samples un-
weighted. Certainly, this is not a good property as hard sam-
ples are always more concerning. Fortunately, the negative
effect cannot be very disastrous. This is because if m is set
overlarge, the approximation Eq.(8) for easy samples will be
invalid and turns to the form Eq.(11) of hard samples, hence
losing its impact.
Interestingly, the scale factor s seems more effective in
boosting the margin. If we set s > 1, then the contribution
of the non-targets j will be boosted if cos(θyi,i) −cos(θj,i)
is small, i.e., its contribution will be ampliﬁed. This coin-
cides the idea of hard negative pair mining, widely adopted in
metric learning [10].
2.3. Real AM-Softmax
We analyzed the property of AM-Softmax, and found that the
margin factor m does not play the role of maximizing the mar-
gin between target and non-target logits. Although the scale
factor s takes the role partly, the margin here is not precise.
It refers to discrimination, rather than the canonical deﬁni-
tion by Vapnik et al. [21], as shown in Eq.(1). In this paper,
we call this ‘intuitive’ deﬁnition of margin in AM-Softmax as
trivial margin, and the canonical deﬁnition of Eq.(1) as real
margin. The major difference between these two deﬁnitions
is that the trivial margin omits the max operation. According
to the analysis in the previous section, this omission leads to
serious consequence: in fact it shuns true max-margin train-
ing.
We will follow the deﬁnition of real margin to modify
the AM-Softmax loss, and call it Real AM-Softmax (RAM-
Softmax). This is achieved by slightly modifying the loss
function of Eq.(4) as follows:
LRAM-Softmax = 1
N
N
X
i=1
log

1+
X
j̸=yi
emax{0,−s(cos(θyi,i)−cos(θj,i)−m)}	
(12)
According to this modiﬁed formulation, if the target logit
is larger than non-target logits by more than m, the loss will
be zero, otherwise a positive loss will be incurred. This will
encourage the model to focus on hard non-target logits (nega-
tive speaker class), and forget easy non-targets that have been
well separated. Therefore, the new loss can cannot be reduced
by over-training on easy non-target logits; attention must be
paid on hard non-target logits. This will balance the contribu-
tion of all classes, which arguably alleviates the discrepancy
between softmax training and the open-set nature in speaker
veriﬁcation. Moreover, (real) max-margin training enjoys a
solid theoretical advantage in model generalization, as shown
by Vapnik [21].
Interestingly, if we focus on the exponential part of the
RAM-Softmax, the loss is quite similar to the triple loss in
metric learning, except that all the non-target logits are treated
as negative pairs. RAM-Softmax therefore can be regarded as
a graft of softmax training and metric learning.
3. EXPERIMENTS
We will compare the AM-Softmax and Real AM-Softmax on
several speaker veriﬁcation tasks. Note that our purpose is
not a SOTA performance; instead, we focus on testing if the
‘correct’ margin works and how it behaves.
3.1. Data
Three datasets were used in our experiments: VoxCeleb [22],
SITW [23] and CNCeleb [24]. More information about these
three datasets is presented below.
VoxCeleb: A large-scale audiovisual speaker dataset col-
lected by the University of Oxford, UK. In our experiments,
the development set of VoxCeleb2 was used to train the x-
vector models, which contains 5,994 speakers in total and en-
tirely disjoints from the VoxCeleb1 and SITW datasets. No
data augmentation was used. VoxCeleb1 was used as the de-
velopment set to tune the hyperparameters, and VoxCeleb1-E
and VoxCeleb1-H were used to test the performance. Note


Table 1. EER(%) results on VoxCeleb1 and SITW.
Objective
Hyperparameters
VoxCeleb1
VoxCeleb1-H
VoxCeleb1-E
SITW.Dev.Core
SITW.Eval.Core
AM-Softmax
m = 0.20, s = 30
1.739
2.895
1.724
2.811
3.362
Real AM-Softmax
m = 0.20, s = 30
1.872
3.068
1.883
3.466
3.718
m = 0.25, s = 30
1.819
2.914
1.781
3.350
3.554
m = 0.30, s = 30
1.755
2.812
1.696
3.003
3.417
m = 0.35, s = 30
1.808
2.888
1.747
2.849
3.335
that the pairs of VoxCeleb1-H are drawn from identities with
the same gender and nationality, hence harder to verify than
those in VoxCeleb1-E.
SITW: A widely-used evaluation dataset, consisting of
299 speakers. In our experiments, Dev.Core was used for
parameter tuning and Eval.Core was used for testing.
CNCeleb: A large-scale speaker dataset collected by Ts-
inghua University3. It contains more than 600k utterances
from 3,000 Chinese celebrities, and the utterances cover 11
different genres, therefore much more challenging than Vox-
Celeb1 and SITW. The entire dataset was split into two parts:
CNCeleb.Train, which involves 2,800 speakers and was used
to train the x-vector models; CNCeleb.Eval, which involves
200 speakers, was used for testing.
3.2. Settings
We follow the x-vector architecture [25] to construct the
speaker embedding model, which accepts 80-dimensional
Fbanks as input features and adopts the ResNet34 topol-
ogy for frame-level feature extraction.
Statistical pooling
strategy is employed to construct utterance-level represen-
tations.
These representations are then transformed by a
fully-connected layer to generate logits and are fed to a soft-
max layer to generate posterior probabilities over speakers.
Once trained, the 512-dimensional activations of the last
fully-connected layer are read out as an x-vector. The simple
cosine distance is used to score the trials in our experiments.
3.3. Results on VoxCeleb1 and SITW
In the ﬁrst experiment, we trained the x-vector models us-
ing VoxCeleb2, and then test the performance on VoxCeleb1
and SITW. The results in terms of equal error rate (EER) are
shown in Table 1. Note that the hyperparameters m and s of
AM-Softmax have been carefully tuned, so the performance
can be regarded as optimized. To put focus on margin m, we
chose the same s in Real AM-Softmax.
Firstly, it can be observed that Real AM-Softmax of-
fers better performance than AM-Softmax in VoxCeleb1-H,
VoxCeleb1-E and SITW.Eval.Core trials, when m was cho-
sen according to the performance on their own development
set. This improvement is not very remarkable but consistent,
demonstrating that the real margin is a correct modiﬁca-
tion. In particular, since s is optimized for AM-Softmax, the
3http://www.openslr.org/82/
improvement obtained with real margin can be regarded be-
lievable. Note that with Real AM-Softmax, the performance
trend on the development set and the evaluation set perfectly
match, which indicates the training is stable and reliable.
3.4. Results on CNCeleb
The results in Table 1 indicate that Real AM-Softmax is more
superior under challenging test conditions. For instance, the
performance improvement with Real AM-Softmax is more
signiﬁcant on VoxCeleb1-H than on VoxCeleb1-E.
To verify this conjecture, we designed an experiment on
CNCeleb, the more challenging dataset. The x-vector mod-
els were trained with CNCeleb.Train, and were tested on
CNCeleb.Eval. Again, the parameters of AM-Softmax were
optimized, and we chose the same s in Real AM-Softmax.
Table 2 shows the EER results with various settings of
m for Real AM-Softmax. It can be observed that Real AM-
Softmax outperforms AM-Softmax on this more challenging
dataset, and the relative improvement is slightly more signiﬁ-
cant than on VoxCeleb1 and SITW.
Table 2. EER(%) results on CNCeleb.
Objective
Hyperparameters
CNCeleb.Eval
AM-Softmax
m = 0.10, s = 30
11.450
Real AM-Softmax
m = 0.10, s = 30
11.618
m = 0.15, s = 30
11.323
m = 0.20, s = 30
11.049
m = 0.25, s = 30
11.422
4. CONCLUSIONS
In this paper we analyze the popular AM-Softmax loss and
identify its inability to conduct real max-margin training.
Based on this analysis, we present a real AM-Softmax loss
following the canonical max-margin deﬁnition.
With this
new loss, hard negative samples are supposed to be more
attended. We tested it on VoxCeleb1, SITW and CNCeleb,
and obtained marginal but consistent performance improve-
ment. These results demonstrate that the modiﬁed real margin
function is valid. Further gains are expected by tuning the
scale and margin factors freely.
Moreover, we conjecture
AAM-Softmax and other margin-based softmax losses can be
improved in the same way as they both deﬁne trivial margin
as AM-Softmax.


5. REFERENCES
[1] David Snyder, Daniel Garcia-Romero, Gregory Sell,
Daniel Povey, and Sanjeev Khudanpur,
“X-vectors:
Robust DNN embeddings for speaker recognition,” in
ICASSP, 2018, pp. 5329–5333.
[2] Joon Son Chung, Jaesung Huh, Seongkyu Mun, Min-
jae Lee, Hee-Soo Heo, Soyeon Choe, Chiheon Ham,
Sunghwan Jung, Bong-Jin Lee, and Icksang Han, “In
defence of metric learning for speaker recognition,” in
INTERSPEECH, 2020, pp. 2977–2981.
[3] Georg Heigold, Ignacio Moreno, Samy Bengio, and
Noam Shazeer,
“End-to-end text-dependent speaker
veriﬁcation,” in ICASSP. IEEE, 2016, pp. 5115–5119.
[4] Lantian Li, Dong Wang, Chao Xing, and Thomas Fang
Zheng, “Max-margin metric learning for speaker recog-
nition,” in ISCSLP, 2016, pp. 1–4.
[5] Chao Li, Xiaokong Ma, Bing Jiang, Xiangang Li,
Xuewei Zhang, Xiao Liu, Ying Cao, Ajay Kannan,
and Zhenyao Zhu,
“Deep speaker:
an end-to-end
neural speaker embedding system,”
arXiv preprint
arXiv:1705.02304, 2017.
[6] Jixuan Wang, Kuan-Chieh Wang, Marc T Law, Frank
Rudzicz, and Michael Brudno, “Centroid-based deep
metric learning for speaker recognition,”
in ICASSP.
IEEE, 2019, pp. 3652–3656.
[7] Yuheng Wei, Junzhao Du, and Hui Liu, “Angular margin
centroid loss for text-independent speaker recognition.,”
in INTERSPEECH, 2020, pp. 3820–3824.
[8] Li Wan, Quan Wang, Alan Papir, and Ignacio Lopez
Moreno, “Generalized end-to-end loss for speaker veri-
ﬁcation,” in ICASSP. IEEE, 2018, pp. 4879–4883.
[9] Anurag Chowdhury and Arun Ross,
“Deepvox: Dis-
covering features from raw audio for speaker recog-
nition in degraded audio signals,”
arXiv preprint
arXiv:2008.11668, 2020.
[10] Herv´e Bredin, “Tristounet: triplet loss for speaker turn
embedding,” in ICASSP. IEEE, 2017, pp. 5430–5434.
[11] Zhongxin Bai and Xiao-Lei Zhang, “Speaker recogni-
tion based on deep learning: An overview,” Neural Net-
works, 2021.
[12] Weicheng Cai, Jinkun Chen, and Ming Li,
“Explor-
ing the encoding layer and loss function in end-to-end
speaker and language recognition system,” in Proceed-
ings of Odyssey: The Speaker and Language Recogni-
tion Workshop, 2018, pp. 74–81.
[13] Na Li, Deyi Tuo, Dan Su, Zhifeng Li, Dong Yu, and
A Tencent, “Deep discriminative embeddings for du-
ration robust speaker veriﬁcation.,” in INTERSPEECH,
2018, pp. 2262–2266.
[14] Yi Liu, Liang He, and Jia Liu,
“Large margin soft-
max loss for speaker veriﬁcation,”
arXiv preprint
arXiv:1904.03479, 2019.
[15] Lantian Li, Zhiyuan Tang, Ying Shi, and Dong Wang,
“Gaussian-constrained training for speaker veriﬁcation,”
in ICASSP. IEEE, 2019, pp. 6036–6040.
[16] Daniel Garcia-Romero and Carol Y Espy-Wilson,
“Analysis of i-vector length normalization in speaker
recognition systems,” in INTERSPEECH, 2011.
[17] Yunqi Cai, Lantian Li, Andrew Abel, Xiaoyan Zhu, and
Dong Wang, “Deep normalization for speaker vectors,”
IEEE/ACM Transactions on Audio, Speech, and Lan-
guage Processing, vol. 29, pp. 733–744, 2020.
[18] Mahdi Hajibabaei and Dengxin Dai,
“Uniﬁed hy-
persphere embedding for speaker recognition,” arXiv
preprint arXiv:1807.08312, 2018.
[19] Feng Wang, Jian Cheng, Weiyang Liu, and Haijun Liu,
“Additive margin softmax for face veriﬁcation,” IEEE
Signal Processing Letters, vol. 25, no. 7, pp. 926–930,
2018.
[20] Xu Xiang, Shuai Wang, Houjun Huang, Yanmin Qian,
and Kai Yu, “Margin matters: Towards more discrim-
inative deep neural network embeddings for speaker
recognition,” in APSIPA ASC. IEEE, 2019, pp. 1652–
1656.
[21] Corinna Cortes and Vladimir Vapnik, “Support-vector
networks,” Machine learning, vol. 20, no. 3, pp. 273–
297, 1995.
[22] Joon Son Chung, Arsha Nagrani, and Andrew Zisser-
man, “VoxCeleb2: Deep speaker recognition,” in IN-
TERSPEECH, 2018, pp. 1086–1090.
[23] Mitchell McLaren, Luciana Ferrer, Diego Castan, and
Aaron Lawson,
“The speakers in the wild (SITW)
speaker recognition database.,”
in INTERSPEECH,
2016, pp. 818–822.
[24] Lantian Li, Ruiqi Liu, Jiawen Kang, Yue Fan, Hao Cui,
Yunqi Cai, Ravichander Vipperla, Thomas Fang Zheng,
and Dong Wang,
“CN-Celeb:
multi-genre speaker
recognition,” arXiv preprint arXiv:2012.12468, 2020.
[25] Hossein Zeinali, Shuai Wang, Anna Silnova, Pavel
Matˇejka, and Oldˇrich Plchot, “BUT system description
to Voxceleb speaker recognition challenge 2019,” arXiv
preprint arXiv:1910.12592, 2019.
