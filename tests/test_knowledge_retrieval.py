import unittest
from unittest.mock import patch

from backend import knowledge_base, server


class KnowledgeRetrievalTests(unittest.TestCase):
    def test_independent_vector_candidate_survives_fusion(self):
        library=knowledge_base.Library()
        lexical=[(2,8.0),(0,3.0)]
        semantic=[(1,0.87),(2,0.82)]
        with patch.object(knowledge_base,'_library',return_value=library), \
             patch.object(library,'keyword',return_value=lexical), \
             patch.object(knowledge_base,'rank_similar',return_value=semantic) as vector:
            result=knowledge_base.search('文档检索',limit=3)
        self.assertEqual(result['mode'],'hybrid')
        self.assertGreater(len(vector.call_args.args[2]),len(lexical))
        self.assertEqual(result['recall']['keyword'][0]['id'],library.passages[2].id)
        self.assertEqual(result['recall']['vector'][0]['id'],library.passages[1].id)
        self.assertEqual(result['hits'][0]['id'],library.passages[2].id)
        only_vector=next(row for row in result['hits'] if row['id']==library.passages[1].id)
        self.assertIsNone(only_vector['keyword_rank'])
        self.assertEqual(only_vector['vector_rank'],1)

    def test_store_visibility_and_replay_date(self):
        doc='store-qinghe-assortment'
        with self.assertRaises(ValueError):
            server.get_api('/api/knowledge/article',{'scope':['public'],'id':[doc]})
        article=server.get_api('/api/knowledge/article',{'scope':['demo'],'id':[doc]})
        self.assertGreaterEqual(len(article['sections']),3)
        self.assertTrue(all(section['text'] for section in article['sections']))
        self.assertEqual(knowledge_base.articles('store',store_id='unknown'),[])
        prior=knowledge_base.articles('industry',as_of='2026-11-29')
        self.assertNotIn('industry-beverage-benchmark',[row['id'] for row in prior])

    def test_missing_embeddings_explicitly_reports_keyword_fallback(self):
        with patch.object(knowledge_base,'rank_similar',side_effect=knowledge_base.EmbeddingsUnavailable):
            result=knowledge_base.search('缺料和排队',category='operations')
        self.assertEqual(result['mode'],'keyword_fallback')
        self.assertEqual(result['recall']['vector'],[])
        self.assertTrue(result['recall']['keyword'])
