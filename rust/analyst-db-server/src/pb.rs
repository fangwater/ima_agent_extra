pub mod v1 {
    tonic::include_proto!("ima.analyst_db.v1");
}

pub const FILE_DESCRIPTOR_SET: &[u8] =
    tonic::include_file_descriptor_set!("analyst_db_descriptor");
