ECAPA-TDNN: Emphasized Channel Attention, Propagation and Aggregation
in TDNN Based Speaker Veriﬁcation
Brecht Desplanques, Jenthe Thienpondt, Kris Demuynck
IDLab, Department of Electronics and Information Systems, imec - Ghent University, Belgium
brecht.desplanques@ugent.be, jenthe.thienpondt@ugent.be
Abstract
Current speaker veriﬁcation techniques rely on a neural network
to extract speaker representations. The successful x-vector ar-
chitecture is a Time Delay Neural Network (TDNN) that ap-
plies statistics pooling to project variable-length utterances into
ﬁxed-length speaker characterizing embeddings. In this paper,
we propose multiple enhancements to this architecture based on
recent trends in the related ﬁelds of face veriﬁcation and com-
puter vision. Firstly, the initial frame layers can be restructured
into 1-dimensional Res2Net modules with impactful skip con-
nections. Similarly to SE-ResNet, we introduce Squeeze-and-
Excitation blocks in these modules to explicitly model channel
interdependencies. The SE block expands the temporal con-
text of the frame layer by rescaling the channels according to
global properties of the recording. Secondly, neural networks
are known to learn hierarchical features, with each layer operat-
ing on a different level of complexity. To leverage this comple-
mentary information, we aggregate and propagate features of
different hierarchical levels. Finally, we improve the statistics
pooling module with channel-dependent frame attention. This
enables the network to focus on different subsets of frames dur-
ing each of the channel’s statistics estimation. The proposed
ECAPA-TDNN architecture signiﬁcantly outperforms state-of-
the-art TDNN based systems on the VoxCeleb test sets and the
2019 VoxCeleb Speaker Recognition Challenge.
Index Terms: speaker recognition, speaker veriﬁcation, deep
neural networks, x-vectors, channel attention
1. Introduction
In recent years, x-vectors [1] and their subsequent improve-
ments [2, 3, 4] have consistently provided state-of-the-art re-
sults on the task of speaker veriﬁcation. Improving upon the
original Time Delay Neural Network (TDNN) architecture is
an active area of research. Usually, the neural networks are
trained on the speaker identiﬁcation task. After convergence,
low dimensional speaker embeddings can be extracted from the
bottleneck layer preceding the output layer to characterize the
speaker in the input recording. Speaker veriﬁcation can be ac-
complished by comparing the two embeddings corresponding
with an enrollment and a test recording to accept or reject the
hypothesis that both recordings contain the same speaker. A
simple cosine distance measurement can be used for this com-
parison. In addition, a more complicated scoring backend can
be trained such as Probabilistic Linear Discriminant Analysis
(PLDA) [5].
The rising popularity of the x-vector system has resulted
in signiﬁcant architectural improvements and optimized train-
ing procedures [6] over the original approach. The topology of
the system was improved by incorporating elements of the pop-
ular ResNet [7] architecture. Adding residual connections be-
tween the frame-level layers has been shown to enhance the em-
beddings [3, 4]. Additionally, residual connections enable the
back-propagation algorithm to converge faster and help avoid
the vanishing gradient problem [7].
The statistics pooling layer in the x-vector system projects
the variable-length input into a ﬁxed-length representation by
gathering simple statistics of hidden node activations across
time. The authors in [8, 9] introduce a temporal self-attention
system to this pooling layer which allows the network to only
focus on frames it deems important. It can also be interpreted as
a Voice Activity Detection (VAD) preprocessing step to detect
the irrelevant non-speech frames.
In this work we propose further architectural enhancements
to the TDNN architecture and statistics pooling layer. We in-
troduce additional skip connections to propagate and aggregate
channels throughout the system. Channel attention that uses a
global context is incorporated in the frame layers and statistics
pooling layer to improve the results even further.
The paper is organized as follows: Section 2 will describe
the current state-of-the-art speaker recognition systems which
will be used as a baseline. Section 3 will explain and motivate
the novel components of our proposed architecture. Section 4
will explain our experimental setup to test the impact of the indi-
vidual components in our architecture on the popular VoxCeleb
datasets [10, 11, 12]. We discuss the results of these experi-
ments in Section 5. In addition, a comparison between popular
state-of-the-art baseline systems will be provided. Section 6
will conclude with a brief overview of our ﬁndings.
2. DNN speaker recognition systems
Two types of DNN-based speaker recognition architectures will
serve as strong baselines to measure the impact of our proposed
architecture: an x-vector and a ResNet based system which both
currently provide state-of-the-art performance on speaker veri-
ﬁcation tasks such as VoxSRC [12].
2.1. Extended-TDNN x-vector
The ﬁrst baseline system is the Extended TDNN x-vector archi-
tecture [2, 3, 4] and improves upon the original x-vector sys-
tem introduced in [1]. The initial frame layers consist of 1-
dimensional dilated convolutional layers interleaved with dense
layers. Every ﬁlter has access to all the features of the previous
layer or input layer. The task of the dilated convolutional layers
is to gradually build up the temporal context. Residual connec-
tions are introduced in all frame-level layers. The frame layers
are followed by an attentive statistics pooling layer that calcu-
lates the mean and standard deviations of the ﬁnal frame-level
features. The attention system [8] allows the model to select
the frames it deems relevant. After the statistics pooling, two
fully-connected layers are introduced with the ﬁrst one acting
as a bottleneck layer to generate the low-dimensional speaker
characterizing embedding.
Copyright © 2020 ISCA
INTERSPEECH 2020
October 25–29, 2020, Shanghai, China
http://dx.doi.org/10.21437/Interspeech.2020-2650
3830


2.2. ResNet-based r-vector
The second baseline system is the r-vector system proposed
in [4]. It is based on the ResNet18 and ResNet34 implemen-
tations of the successful ResNet architecture [7]. The convo-
lutional frame layers of this network process the features as a
2-dimensional signal before collecting the mean and standard
deviation statistics in the pooling layer. See [4] for more details
about the topology.
3. Proposed ECAPA-TDNN architecture
In this section, we examine some of the limitations of the x-
vector architecture and incorporate potential solutions in our
ECAPA-TDNN architecture. The following subsections will
focus on frame-level and pooling-level enhancements.
An
overview of the complete architecture is given by Figure 2. BN
stands for Batch Normalization [13] and the non-linearities are
Rectiﬁed Linear Units (ReLU) unless speciﬁed otherwise.
3.1. Channel- and context-dependent statistics pooling
In recent x-vector architectures, soft self-attention is used
for calculating weighted statistics in the temporal pooling
layer [8]. Success with multi-headed attention has shown that
certain speaker properties can be extracted on different sets of
frames [9]. Due to these results, we argue that it might be bene-
ﬁcial to extend this temporal attention mechanism even further
to the channel dimension. This enables the network to focus
more on speaker characteristics that do not activate on identi-
cal or similar time instances, e.g. speaker-speciﬁc properties of
vowels versus speaker-speciﬁc properties of consonants.
We implement the attention mechanism as described in [8]
and adapt it to be channel-dependent:
et,c = vT
c f(Wht + b) + kc,
(1)
where ht are the activations of the last frame layer at time step
t. The parameters W ∈RR×C and b ∈RR×1 project the
information for self-attention into a smaller R-dimensional rep-
resentation that is shared across all C channels to reduce the pa-
rameter count and risk of overﬁtting. After a non-linearity f(·)
this information is transformed to a channel-dependent self-
attention score through a linear layer with weights vc ∈RR×1
and bias kc. This scalar score et,c is then normalized over all
frames by applying the softmax function channel-wise across
time:
αt,c =
exp(et,c)
PT
τ exp(eτ,c)
.
(2)
The self-attention score αt,c represents the importance of
each frame given the channel and is used to calculate the
weighted statistics of channel c. For each utterance the chan-
nel component ˜µc of the weighted mean vector ˜µ˜µ˜µ is estimated
as:
˜µc =
T
X
t
αt,cht,c.
(3)
The channel component ˜σc of the weighted standard deviation
vector ˜σ˜σ˜σ is constructed as follows:
˜σc =
v
u
u
t
T
X
t
αt,ch2
t,c −˜µ2c.
(4)
The ﬁnal output of the pooling layer is given by concatenating
the vectors of the weighted mean ˜µ˜µ˜µ and weighted standard de-
viation ˜σ˜σ˜σ.
Furthermore, we expand the temporal context of the pool-
ing layer by allowing the self-attention to look at global prop-
erties of the utterance. We concatenate the local input ht in (1)
with the global non-weighted mean and standard deviation of
ht across the time domain. This context vector should allow the
attention mechanism to adapt itself to global properties of the
utterance such as noise or recording conditions.
3.2. 1-Dimensional Squeeze-Excitation Res2Blocks
The temporal context of frame layers in the original x-vector
system is limited to 15 frames. As the network apparently ben-
eﬁts from a wider temporal context [2, 4, 3] we argue it could be
beneﬁcial to rescale the frame-level features given global prop-
erties of the recording, similar to the global context in the atten-
tion module described above. For this purpose we introduce 1-
dimensional Squeeze-Excitation (SE) blocks, as this computer
vision approach to model global channel interdependencies has
been proved successful [14, 15].
The ﬁrst component of an SE-block is the squeeze operation
which generates a descriptor for each channel. The squeeze
operation simply consists of calculating the mean vector z of
the frame-level features across the time domain:
z = 1
T
T
X
t
ht.
(5)
The descriptors in z are then used in the excitation operation to
calculate a weight for each channel. We deﬁne the subsequent
excitation operation as:
s = σ(W 2f(W 1z + b1) + b2)
(6)
with σ(·) denoting the sigmoid function, f(·) a non-linearity,
W 1 ∈RR×C and W 2 ∈RC×R. This operation acts as a bot-
tleneck layer with C and R referring to the number of input
channels and reduced dimensionality respectively. The result-
ing vector s contains weights sc between zero and one, which
are applied to the original input through channel-wise multipli-
cation
˜hc = schc
(7)
The 1-dimensional SE-block can be integrated in the x-
vector architecture in various ways, with using them after each
dilated convolution being the most straightforward one. How-
ever, we want to combine them with the beneﬁts of residual
connections [7]. Simultaneously, we do not want to increase
the total amount of parameters too much compared to the base-
line systems. The SE-Res2Block shown in Figure 1 incorporates
the requirements mentioned above. We contain the dilated con-
volutions with a preceding and succeeding dense layer with a
context of 1 frame. The ﬁrst dense layer can be used to reduce
the feature dimension, while the second dense layer restores the
number of features to the original dimension. This is followed
by an SE-block to scale each channel. The whole unit is covered
by a skip connection.
The use of these traditional ResBlocks makes it easy to in-
corporate advancements concerning this popular computer vi-
sion architecture. The recent Res2Net module [16], for exam-
ple, enhances the central convolutional layer so that it can pro-
cess multi-scale features by constructing hierarchical residual-
like connections within. The integration of this module im-
proves performance, while signiﬁcantly reducing the number
of model parameters.
3831


Figure 1: The SE-Res2Block of the ECAPA-TDNN architecture.
The standard Conv1D layers have a kernel size of 1. The central
Res2Net [16] Conv1D with scale dimension s = 8 expands the
temporal context through kernel size k and dilation spacing d.
3.3. Multi-layer feature aggregation and summation
The original x-vector system only uses the feature map of the
last frame-layer for calculating the pooled statistics. Given the
hierarchical nature of a TDNN, these deeper level features are
the most complex ones and should be strongly correlated with
the speaker identities. However, due to evidence in [17, 18] we
argue that the more shallow feature maps can also contribute
towards more robust speaker embeddings. For each frame, our
proposed system concatenates the output feature maps of all
the SE-Res2Blocks. After this Multi-layer Feature Aggregation
(MFA), a dense layer processes the concatenated information to
generate the features for the attentive statistics pooling.
Another, complementary way to exploit multi-layer infor-
mation is to use the output of all preceding SE-Res2Blocks
and initial convolutional layer as input for each frame layer
block [17, 19]. We implement this by deﬁning the residual con-
nection in each SE-Res2Block as the sum of the outputs of all
the previous blocks. We opt for a summation of the feature maps
instead of concatenation to restrain the model parameter count.
The ﬁnal architecture without the summed residual connections
is shown in Figure 2.
4. Experimental setup
4.1. Training the speaker embedding extractors
We apply the ﬁxed-condition VoxSRC 2019 training restric-
tions [12] and only use the development part of the VoxCeleb2
dataset [11] with 5994 speakers as training data. A small subset
of about 2% of the data is reserved as a validation set for hy-
perparameter optimization. It is a well known fact that neural
networks beneﬁt from data augmentation which generates ex-
tra training samples. We generate a total of 6 extra samples for
each utterance. The ﬁrst set of augmentations follow the Kaldi
recipe [2] in combination with the publicly available MUSAN
dataset (babble, noise) [20] and the RIR dataset (reverb) pro-
vided in [21]. The remaining three augmentations are generated
with the open-source SoX (tempo up, tempo down) and FFm-
peg (alternating opus or aac compression) libraries.
Figure 2: Network topology of the ECAPA-TDNN. We denote k
for kernel size and d for dilation spacing of the Conv1D layers
or SE-Res2Blocks. C and T correspond to the channel and tem-
poral dimension of the intermediate feature-maps respectively.
S is the number of training speakers.
The input features are 80-dimensional MFCCs from a
25 ms window with a 10 ms frame shift. Two second random
crops of the MFCCs feature vectors are normalized through
cepstral mean subtraction and no voice activity detection is
applied.
As a ﬁnal augmentation step, we apply SpecAug-
ment [22] on the log mel spectrogram of the samples. The al-
gorithm randomly masks 0 to 5 frames in the time domain and
0 to 10 channels in the frequency domain.
All models are trained with a cyclical learning rate varying
between 1e-8 and 1e-3 using the triangular2 policy as described
in [23] in conjunction with the Adam optimizer [24]. The du-
ration of one cycle is set to 130k iterations. All systems are
trained using AAM-softmax [6, 25] with a margin of 0.2 and
softmax prescaling of 30 for 4 cycles. To prevent overﬁtting,
we apply a weight decay on all weights in the model of 2e-5,
except for the AAM-softmax weights, which uses 2e-4. The
mini-batch size for training is 128.
We study two setups of the proposed ECAPA-TDNN archi-
tecture with either 512 or 1024 channels in the convolutional
frame layers. The dimension of the bottleneck in the SE-Block
and the attention module is set to 128. The scale dimension s in
the Res2Block [16] is set to 8. The number of nodes in the ﬁnal
fully-connected layer is 192. The performance of this system
will be compared to the baselines described in Section 2.
4.2. Speaker veriﬁcation
Speaker embeddings are extracted from the ﬁnal fully-
connected layer for all systems. Trial scores are produced us-
ing the cosine distance between embeddings. Subsequently, all
the scores are normalized using adaptive s-norm [26, 27]. The
3832


Table 1: EER and MinDCF performance of all systems on the standard VoxCeleb1 and VoxSRC 2019 test sets.
Architecture
# Params
VoxCeleb1
VoxCeleb1-E
VoxCeleb1-H
VoxSRC19
EER(%)
MinDCF
EER(%)
MinDCF
EER(%)
MinDCF
EER(%)
E-TDNN
6.8M
1.49
0.1604
1.61
0.1712
2.69
0.2419
1.81
E-TDNN (large)
20.4M
1.26
0.1399
1.37
0.1487
2.35
0.2153
1.61
ResNet18
13.8M
1.47
0.1772
1.60
0.1789
2.88
0.2672
1.97
ResNet34
23.9M
1.19
0.1592
1.33
0.1560
2.46
0.2288
1.57
ECAPA-TDNN (C=512)
6.2M
1.01
0.1274
1.24
0.1418
2.32
0.2181
1.32
ECAPA-TDNN (C=1024)
14.7M
0.87
0.1066
1.12
0.1318
2.12
0.2101
1.22
imposter cohort consists of the speaker-wise averages of the
length-normalized embeddings of all training utterances. The
size of the imposter cohort was set to 1000 for the VoxCeleb
test sets and to a more robust value of 50 for the cross-dataset
VoxSRC 2019 evaluation.
4.3. Evaluation protocol
The system is evaluated on the popular VoxCeleb1 test sets [10]
and VoxSRC 2019 evaluation set [12]. Performance will be
measured by providing the Equal Error Rate (EER) and the min-
imum normalized detection cost MinDCF with Ptarget = 10−2
and CF A = CMiss = 1. A concise ablation study is used to
gain a deeper understanding how each of the proposed improve-
ments affects the performance.
5. Results
A performance overview of the baseline systems described in
Section 2 and our proposed ECAPA-TDNN system is given in
Table 1, together with the number of model parameters in the
embedding extractor. We implement two setups with the num-
ber of ﬁlters C in the convolutional layers either set to 512
or 1024. Our proposed architecture signiﬁcantly outperforms
all baselines while using fewer model parameters. The larger
ECAPA-TDNN system gives an average relative improvement
of 18.7% in EER and 12.5% in MinDCF over the best scor-
ing baseline for each test set. We note that the performance
of the baselines supersedes the numbers reported in [3, 4] in
most cases. We continue with an ablation study of the individ-
ual components introduced in Section 3. An overview of these
results is given in Table 2.
Table 2: Ablation study of the ECAPA-TDNN architecture.
Systems
EER(%)
MinDCF
ECAPA-TDNN (C=512)
1.01
0.1274
A.1
Attentive Statistics [8]
1.12
0.1316
A.2
Channel Att. w/o Context
1.03
0.1288
B.1
No SE-Block
1.27
0.1446
B.2
No Res2Net-Block
1.07
0.1316
C.1
No MFA
1.10
0.1311
C.2
No Res. Connections
1.08
0.1310
C.3
No Sum Res. Connections
1.08
0.1217
To measure the impact of our proposed attention mod-
ule, we run an experiment A.1, that uses the attention module
from [8].
We also run a separate experiment A.2 that does
not supply the context vector to the proposed attention. The
channel- and context-dependent statistics pooling system im-
proves the EER and MinDCF metric with 9.8% and 3.2%, re-
spectively. This conﬁrms the beneﬁts of applying different tem-
poral attention to each channel. Addition of the context vector
results in very small performance gains with the system rel-
atively improving about 1.9% in EER and 1.1% in MinDCF.
Nonetheless, this strengthens our belief that a TDNN-based ar-
chitecture should try to exploit global context information.
This intuition is conﬁrmed with experiment B.1 that clearly
shows the importance of the SE-blocks described in Section 3.2.
Incorporating the SE-modules in the Res2Blocks results in rela-
tive improvements of 20.5% in EER and 11.9% in the MinDCF
metric. This indicates that the limited temporal context of the
frame-level features is insufﬁcient and should be complemented
with global utterance-based information. In experiment B.2 we
replaced the multi-scale features of the Res2Blocks with the
standard central dilated 1D convolutional of the ResNet coun-
terpart.
Aside from a substantial 30% relative reduction in
model parameters, the multi-scale Res2Net approach also leads
towards a relative improvement of 5.6% in EER and 3.2% in
MinDCF.
In experiment C.1, we only use the output of the ﬁnal SE-
Res2Block instead of aggregating the information of all SE-
Res2Blocks. Aggregation of the outputs leads to relative im-
provements of 8.2% in EER and 2.8% in the MinDCF value.
Removing all residual connections (experiment C.2) shows a
similar rate of degradation. Replacing a standard ResNet skip
connection in the SE-Res2Blocks by the sum of the outputs
of all previous SE-Res2Blocks improves the EER with 6.5%,
while slightly degrading the MinDCF score in experiment C.3.
However, experiments during the recently held Short-duration
Speaker Veriﬁcation (SdSV) Challenge 2020 [28] convinced us
to incorporate summed residuals in the ﬁnal ECAPA-TDNN ar-
chitecture. The strong results in this challenge show the archi-
tecture generalizes well to other domains [29].
6. Conclusion
In this paper we presented ECAPA-TDNN, a novel TDNN-
based speaker embedding extractor for speaker veriﬁcation. We
built further upon the original x-vector architecture and put
more Emphasis on Channel Attention, Propagation and Aggre-
gation. The incorporation of Squeeze-Excitation blocks, multi-
scale Res2Net features, extra skip connections and channel-
dependent attentive statistics pooling, led to signiﬁcant relative
improvements of 19% in EER on average over strong baseline
systems on the VoxCeleb and VoxSRC 2019 evaluation sets.
3833


7. References
[1] D. Snyder, D. Garcia-Romero, G. Sell, D. Povey, and S. Khudan-
pur, “X-vectors: Robust DNN embeddings for speaker recogni-
tion,” in Proc. ICASSP, 2018, pp. 5329–5333.
[2] D. Snyder, D. Garcia-Romero, G. Sell, A. McCree, D. Povey, and
S. Khudanpur, “Speaker recognition for multi-speaker conversa-
tions using x-vectors,” in Proc. ICASSP, 2019, pp. 5796–5800.
[3] D. Garcia-Romero, A. McCree, D. Snyder, and G. Sell, “JHU-
HLTCOE system for the VoxSRC speaker recognition challenge,”
in Proc. ICASSP, 2020, pp. 7559–7563.
[4] H. Zeinali, S. Wang, A. Silnova, P. Matˇejka, and O. Plchot, “BUT
system description to VoxCeleb speaker recognition challenge
2019,” 2019.
[5] S. Ioffe, “Probabilistic linear discriminant analysis,” in ECCV,
2006, pp. 531–542.
[6] J. Deng, J. Guo, N. Xue, and S. Zafeiriou, “ArcFace: Additive
angular margin loss for deep face recognition,” in 2019 IEEE/CVF
CVPR, 2019, pp. 4685–4694.
[7] K. He, X. Zhang, S. Ren, and J. Sun, “Deep residual learning for
image recognition,” in IEEE/CVF CVPR, 2016, pp. 770–778.
[8] K. Okabe, T. Koshinaka, and K. Shinoda, “Attentive statistics
pooling for deep speaker embedding,” in Proc. Interspeech, 2018,
pp. 2252–2256.
[9] Y. Zhu, T. Ko, D. Snyder, B. K.-W. Mak, and D. Povey, “Self-
attentive speaker embeddings for text-independent speaker veriﬁ-
cation,” in Proc. Interspeech, 2018, pp. 3573–3577.
[10] A. Nagrani, J. S. Chung, and A. Zisserman, “VoxCeleb: A large-
scale speaker identiﬁcation dataset,” in Proc. Interspeech, 2017,
pp. 2616–2620.
[11] J. S. Chung, A. Nagrani, and A. Zisserman, “VoxCeleb2: Deep
speaker recognition,” in Proc. Interspeech, 2018, pp. 1086–1090.
[12] J. S. Chung, A. Nagrani, E. Coto, W. Xie, M. McLaren, D. A.
Reynolds, and A. Zisserman, “VoxSRC 2019: The ﬁrst VoxCeleb
speaker recognition challenge,” 2019.
[13] S. Ioffe and C. Szegedy, “Batch normalization: Accelerating deep
network training by reducing internal covariate shift,” in Proc.
ICML, 2015, pp. 448–456.
[14] J. Hu, L. Shen, and G. Sun, “Squeeze-and-Excitation networks,”
in Proc. IEEE/CVF CVPR, 2018, pp. 7132–7141.
[15] J. Zhou, T. Jiang, Z. Li, L. Li, and Q. Hong, “Deep speaker em-
bedding extraction with channel-wise feature responses and ad-
ditive supervision softmax loss function,” in Proc. Interspeech,
2019, pp. 2883–2887.
[16] S. Gao, M.-M. Cheng, K. Zhao, X. Zhang, M.-H. Yang, and
P. H. S. Torr, “Res2Net: A new multi-scale backbone architec-
ture,” IEEE TPAMI, 2019.
[17] J. Lee and J. Nam, “Multi-level and multi-scale feature aggrega-
tion using sample-level deep convolutional neural networks for
music classiﬁcation,” 2017.
[18] Z. Gao, Y. Song, I. McLoughlin, P. Li, Y. Jiang, and L.-R. Dai,
“Improving Aggregation and Loss Function for Better Embedding
Learning in End-to-End Speaker Veriﬁcation System,” in Proc.
Interspeech, 2019, pp. 361–365.
[19] D. Povey, G. Cheng, Y. Wang, K. Li, H. Xu, M. Yarmohammadi,
and S. Khudanpur, “Semi-orthogonal low-rank matrix factoriza-
tion for deep neural networks,” in Proc. Interspeech, 2018, pp.
3743–3747.
[20] D. Snyder, G. Chen, and D. Povey, “MUSAN: A music, speech,
and noise corpus,” 2015.
[21] T. Ko, V. Peddinti, D. Povey, M. L. Seltzer, and S. Khudanpur,
“A study on data augmentation of reverberant speech for robust
speech recognition,” in Proc. ICASSP, 2017, pp. 5220–5224.
[22] D. S. Park, W. Chan, Y. Zhang, C.-C. Chiu, B. Zoph, E. D.
Cubuk, and Q. V. Le, “SpecAugment: A simple data augmen-
tation method for automatic speech recognition,” in Proc. Inter-
speech, 2019.
[23] L. N. Smith, “Cyclical learning rates for training neural net-
works,” in IEEE WACV, 2017, pp. 464–472.
[24] D. Kingma and J. Ba, “Adam: A method for stochastic optimiza-
tion,” Proc. ICLR, 2014.
[25] X. Xiang, S. Wang, H. Huang, Y. Qian, and K. Yu, “Margin mat-
ters: Towards more discriminative deep neural network embed-
dings for speaker recognition,” 2019.
[26] Z. N. Karam, W. M. Campbell, and N. Dehak, “Towards reduced
false-alarms using cohorts,” in 2011 IEEE International Confer-
ence on Acoustics, Speech and Signal Processing (ICASSP), 2011,
pp. 4512–4515.
[27] S. Cumani, P. Batzu, D. Colibro, C. Vair, P. Laface, and V. Vasi-
lakakis, “Comparison of speaker recognition approaches for real
applications,” in Proc. Interspeech, 2011, pp. 2365–2368.
[28] H. Zeinali, K. A. Lee, J. Alam, and L. Burget, “Short-duration
speaker veriﬁcation (SdSV) challenge 2020: the challenge evalu-
ation plan,” 2019.
[29] J. Thienpondt, B. Desplanques, and K. Demuynck, “Cross-lingual
speaker veriﬁcation with domain-balanced hard prototype min-
ing and language-dependent score normalization,” in Proc. Inter-
speech, 2020.
3834
