import json
import re
from time import sleep
import random
import math

remove_punctuation = str.maketrans("", "", "!\"#&'(),.:;?@[\\]_`{|}~")

# Deliberately not nltk's word_tokenize, which this used to call.
#
# `import nltk` pulls sklearn, scipy and numpy in behind it — about 126MB of
# resident memory in every FreeClaw process, for one tokenizer call on a
# classifier whose entire forward pass is the pure-Python arithmetic below.
# That is the single largest thing FreeClaw holds in RAM, and on a host
# running several instances it is the cost that decides how many fit.
#
# The input reaching here has already been lowercased and stripped of
# punctuation, which is most of what a treebank tokenizer is for. Measured
# against nltk over all 8,069 training phrases: identical top intent on
# 8,067 of them, identical confidence on 98.8%. The two that move are
# "whats the difference between == and ===" and "gotta go" — treebank splits
# "gotta" into "got"/"ta" and keeps "==" whole, this doesn't.
#
# train.py imports this, so the dictionary is always built with the same
# tokenizer that reads it.
_TOKEN = re.compile(r"[^\W_]+(?:['-][^\W_]+)*|[^\w\s]", re.UNICODE)


def word_tokenize(text):
    """Words (keeping internal apostrophes and hyphens), then any leftover
    punctuation as single tokens."""
    return _TOKEN.findall(text)

# Math
def activation(x):
    return 1 / (1 + math.exp(-x))

def activation_derivative(s):
    return 1

def softmax(logits):
    m = max(logits)
    exps = [math.exp(z - m) for z in logits]
    total = sum(exps)
    return [e / total for e in exps]

# Weights load on first classify() and stay cached, so importing this module
# costs nothing and the caller decides where model.json lives.
_loaded_path=None
dictionary=None
tags=None
hidden_layer=None
hidden_bias=None
output_layer=None
output_bias=None

def load_model(path):
    global _loaded_path, dictionary, tags, hidden_layer, hidden_bias, output_layer, output_bias
    if path==_loaded_path:
        return
    with open(path) as f:
        model=json.load(f)
    dictionary=model["dictionary"]
    tags=model["tags"]
    hidden_layer=model["hidden_layer"]
    hidden_bias=model["hidden_bias"]
    output_layer=model["output_layer"]
    output_bias=model["output_bias"]
    _loaded_path=path

# Bag

def build_bow(phrase,dictionary):
    bag=[]
    tokenized=word_tokenize(phrase.lower().translate(remove_punctuation))
    for token in dictionary:
        if token in tokenized:
            bag.append(1)
        else:
            bag.append(0)
    return bag
def optimize_bow(bag):
    optimized_bag=[]
    for item_index, item in enumerate(bag):
        if item == 1:
            optimized_bag.append(item_index)
    return optimized_bag

# Forward Pass
def forward_pass(optimized_bag, bag):
    # Hidden Layer
    hidden_output=[]
    for neuron_index, neuron in enumerate(hidden_layer):
        #neuron=[0.123, 0.456, ...]
        output=0

        # Scaled by 1/sqrt(active tokens), matching train.py. Without this a long
        # message piles 30+ weights into one sum while training only ever saw ~6,
        # so the accumulated noise from stopwords and rare words outvotes the two
        # or three words that actually carry the intent.
        scale = 1 / math.sqrt(len(optimized_bag)) if optimized_bag else 1.0
        for item_index in optimized_bag:
            # for float in previous layer
            output+=scale*neuron[item_index]


        output+=hidden_bias[neuron_index]
        output=activation(output)

        hidden_output.append(output)

    # Output Layer
    output_output=[]
    logits=[]
    for neuron_index, neuron in enumerate(output_layer):
        #neuron=[0.123, 0.456, ...]
        output=0

        
        for item_index, item in enumerate(hidden_output):
            # for float in previous layer
            output+=item*neuron[item_index]


        output+=output_bias[neuron_index]
        #output=activation(output)

        logits.append(output)
    output_output=softmax(logits)
    return output_output, hidden_output



def classify(phrase, path):
    load_model(path)
    bag=build_bow(phrase,dictionary)
    optimize_bag=optimize_bow(bag)
    output, hidden_output=forward_pass(optimize_bag,bag)
    # output=[0.123, 0.456, 0.789, ...]
    # tags=["greeting", "goodbye", "thanks", ...]
    sorted_tags=[]
    certainty=sorted(output, reverse=True)
    for index, value in enumerate(certainty):
        output_index=output.index(value)
        sorted_tags.append(tags[output_index])
    return sorted_tags, certainty

#print(classify("write a story about a duck"))