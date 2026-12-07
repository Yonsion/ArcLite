from arclite.core.models import (
    DomainSpec,
    DomainType,
    EngineCapabilities,
    FieldSpec,
    LogicalFieldType,
)
from arclite.core.validator import (
    is_system_field,
    is_system_table,
    normalize_excel_field_type,
    validate_cell_value,
    validate_field_spec,
)


def test_system_guards():
    for name in ("OBJECTID", "objectid", "FID", "SHAPE", "Shape_Area", "Shape_Length", "GlobalID"):
        assert is_system_field(name)
    assert not is_system_field("DLBM")
    for tbl in ("GDB_Items", "GDB_ObjectClasses", "MSysObjects", "Parcel_Shape_Index"):
        assert is_system_table(tbl)
    assert not is_system_table("XZQ")


def test_shapefile_10_byte_utf8_limit_and_reserved_words():
    shp_caps = EngineCapabilities(
        has_feature_datasets=False,
        has_standalone_tables=False,
        read_aliases=False,
        read_domains=False,
        edit_attributes=True,
        delete_features=True,
        add_fields=True,
        delete_fields=True,
        alter_fields=True,
        edit_geometry=False,
        transactional_rollback=False,
        atomic_file_rewrite=False,
        sql_dialect="OGRSQL",
        max_field_name_bytes=10,
        max_text_width=254,
    )
    errs = validate_field_spec(FieldSpec("地类编码", LogicalFieldType.TEXT, width=50), set(), shp_caps)
    assert any("10" in e for e in errs)
    assert validate_field_spec(FieldSpec("SELECT", LogicalFieldType.TEXT, width=20), set(), shp_caps)
    assert validate_field_spec(FieldSpec("123ABC", LogicalFieldType.LONG), set(), shp_caps)
    assert validate_field_spec(FieldSpec("DLBM", LogicalFieldType.TEXT, width=20), {"dlbm"}, shp_caps)
    assert validate_field_spec(FieldSpec("DLBM", LogicalFieldType.TEXT, width=50), set(), shp_caps) == []


def test_domain_and_type_cell_validation():
    f_code = FieldSpec("DLBM", LogicalFieldType.TEXT, width=10, nullable=False, domain_name="DM_DL")
    d_coded = DomainSpec("DM_DL", DomainType.CODED, LogicalFieldType.TEXT, coded_values={"0101": "水田"})
    assert validate_cell_value("0101", f_code, d_coded)[0] is True
    assert validate_cell_value("9999", f_code, d_coded)[0] is False
    assert validate_cell_value(None, f_code, d_coded)[0] is False

    f_num = FieldSpec("MJ", LogicalFieldType.DOUBLE, nullable=True, domain_name="DM_MJ")
    d_rng = DomainSpec("DM_MJ", DomainType.RANGE, LogicalFieldType.DOUBLE, min_value=0.0, max_value=100.0)
    ok, parsed, _ = validate_cell_value("42.5", f_num, d_rng)
    assert ok and parsed == 42.5
    assert validate_cell_value("-1", f_num, d_rng)[0] is False
    assert validate_cell_value("", f_num, d_rng) == (True, None, "")

    assert normalize_excel_field_type("短整型") == LogicalFieldType.SHORT
    assert normalize_excel_field_type("Text") == LogicalFieldType.TEXT
