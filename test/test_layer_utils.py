# -*- coding: utf-8 -*-
import unittest
import sys
import os

# Ajouter le parent au path pour pouvoir importer layer_utils
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from layer_utils import is_geojson, create_vector_layer
from layer_factory import LayerFactory
from qgis.core import QgsApplication, QgsVectorLayer

class TestLayerUtils(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Initialisation de QGIS pour les tests
        cls.qgs = QgsApplication([], False)
        cls.qgs.initQgis()

    @classmethod
    def tearDownClass(cls):
        cls.qgs.exitQgis()

    def test_is_geojson(self):
        # Cas positif: FeatureCollection
        data = {'type': 'FeatureCollection', 'features': []}
        self.assertTrue(is_geojson(data))

        # Cas positif: Feature
        data = {'type': 'Feature', 'geometry': None, 'properties': {}}
        self.assertTrue(is_geojson(data))

        # Cas négatif: Liste
        data = []
        self.assertFalse(is_geojson(data))

        # Cas négatif: Dict sans type correct
        data = {'type': 'Point', 'coordinates': [0, 0]}
        self.assertFalse(is_geojson(data))

        # Cas négatif: None
        self.assertFalse(is_geojson(None))

    def test_create_vector_layer(self):
        data = [
            {'id': 1, 'name': 'Point A', 'geom': '{"type": "Point", "coordinates": [47.5, -18.9]}'},
            {'id': 2, 'name': 'Point B', 'geom': '{"type": "Point", "coordinates": [47.6, -19.0]}'}
        ]
        layer = create_vector_layer(data, "Test Layer", geom_field='geom')

        self.assertIsNotNone(layer)
        self.assertTrue(layer.isValid())
        self.assertEqual(layer.name(), "Test Layer")
        self.assertEqual(layer.featureCount(), 2)

        # Vérifier les champs
        fields = layer.fields()
        self.assertIn('id', [f.name() for f in fields])
        self.assertIn('name', [f.name() for f in fields])
        self.assertNotIn('geom', [f.name() for f in fields])

    def test_tables_without_geometry_load_in_memory(self):
        rows = [{'id': 1, 'name': 'Alice'}, {'id': 2, 'name': 'Bob'}]
        for create in (create_vector_layer, LayerFactory.create_table_layer_from_json):
            with self.subTest(factory=create.__name__):
                layer = create(rows, 'Membres')
                self.assertIsNotNone(layer)
                self.assertTrue(layer.isValid())
                self.assertFalse(layer.isSpatial())
                self.assertEqual(layer.featureCount(), 2)
                self.assertEqual([feature['name'] for feature in layer.getFeatures()], ['Alice', 'Bob'])

    def test_all_null_geometry_loads_as_table(self):
        layer = create_vector_layer([{'id': 1, 'geom': None}], 'Sans coordonnées')
        self.assertIsNotNone(layer)
        self.assertTrue(layer.isValid())
        self.assertFalse(layer.isSpatial())
        self.assertEqual(layer.featureCount(), 1)

    def test_null_first_geometry_does_not_discard_later_geometries(self):
        rows = [{'id': 1, 'geom': None}, {'id': 2, 'geom': {
            'type': 'MultiPoint', 'coordinates': [[47.5, -18.9], [47.6, -19.0]],
        }}]
        layer = create_vector_layer(rows, 'Coordonnées partielles')
        self.assertIsNotNone(layer)
        self.assertTrue(layer.isSpatial())
        self.assertEqual(layer.featureCount(), 2)
        features = list(layer.getFeatures())
        self.assertFalse(features[0].hasGeometry())
        self.assertTrue(features[1].hasGeometry())

if __name__ == '__main__':
    unittest.main()
