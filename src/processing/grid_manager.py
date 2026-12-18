import os
import logging
from zonda_rotgrid.core import create_rotated_grid, create_latlon_grid
from utilities.utilities import shell_command, convert_to_fortran_bool, domain_label, nesting_group_label, compute_resolution_from_rnbk, is_version_greater_equal, LOG_PADDING_ERROR, LOG_INDENTATION_STR



class GridManager:

    def __init__( self, config, workspace_path,
                  institution_input_grids_dir="/net/co2/c2sm-data/icon-grids/",
                  icon_gridgen_namelist_filename="nml_gridgen",
                  iconsub_namelist_filename_global="nml_iconsub",
                  use_apptainer=False ):

        self.config = config
        self.workspace_path = workspace_path

        self.institution_input_grids_dir = institution_input_grids_dir
        self.icon_gridgen_namelist_filename = icon_gridgen_namelist_filename
        self.iconsub_namelist_filename_global = iconsub_namelist_filename_global
        self.use_apptainer = use_apptainer

        self.zonda_config = self.config["zonda"]
        self.globals_config = self.config["globals"]
        self.domains_config = self.config["domains"]

        self.request_name = self.zonda_config["request_name"]

        self.icontools_tag = self.zonda_config.get("icontools_tag", "latest")

        n_domains = len(self.domains_config)

        self.icontools_dirs = [None] * n_domains
        self.grid_dirs = [None] * n_domains
        self.grid_filenames = [None] * n_domains

        self.iconsub_namelist_filenames = [None] * n_domains

        self.grid_sources = [None] * n_domains
        self.valid_grid_sources = ["input_grid", "icontools"]

        for domain_config in self.domains_config:
            domain_id = domain_config["domain_id"]
            domain_idx = domain_id - 1

            self.iconsub_namelist_filenames[domain_idx] = f"{iconsub_namelist_filename_global}_{domain_label(domain_id)}"

            for grid_source in self.valid_grid_sources:
                if grid_source in domain_config:
                    self.grid_sources[domain_idx] = grid_source

                    break
            else:
                logging.error(f"No valid grid generation method defined in config for domain {domain_id}!")
                raise KeyError(f"Missing one of these entries in JSON config: {self.valid_grid_sources}!")

        if self.use_apptainer:
            self.icontools_container_image = os.path.join(self.workspace_path, "icon_tools.sif")
        else:
            self.icontools_container_image = f"execute:{self.icontools_tag}"


    def make_icontools_dirs(self, nesting_groups, logging_indentation_level=0):
        logging.info(f"{LOG_INDENTATION_STR*logging_indentation_level}Make directories for ICON Tools.")

        for nesting_group_idx, nesting_group in enumerate(nesting_groups):
            primary_domain_idx = nesting_group[0] - 1
            nesting_group_id = nesting_group_idx + 1
            nesting_group_grid_sources = []

            for domain_id in nesting_group:
                domain_idx = domain_id - 1

                self.icontools_dirs[domain_idx] = os.path.join(self.workspace_path, f"icontools_{nesting_group_label(nesting_group_id)}")

                nesting_group_grid_sources.append(self.grid_sources[domain_idx])

            if "icontools" in nesting_group_grid_sources:
                os.makedirs(self.icontools_dirs[primary_domain_idx], exist_ok=True)
                logging.info(f"{LOG_INDENTATION_STR*(logging_indentation_level+1)}Created directory \"{self.icontools_dirs[primary_domain_idx]}\".")


    def write_icon_gridgen_namelist(self, nesting_group, input_grid_filename=None, logging_indentation_level=0):
        logging.info(f"{LOG_INDENTATION_STR*logging_indentation_level}Write ICON gridgen namelist.")

        start_from_input_grid = input_grid_filename is not None

        primary_domain_id = nesting_group[0]
        primary_domain_idx = primary_domain_id - 1

        if start_from_input_grid:
            parent_id_primary_domain = self.domains_config[primary_domain_idx+1]["icontools"]["parent_id"] - 1
        else:
            parent_id_primary_domain = self.domains_config[primary_domain_idx]["icontools"]["parent_id"]

        # Create parent_id comma-separated list and ensure first local domain has parent_id=0
        parent_id = "0"
        for domain_id in nesting_group[1:]:
            parent_id += f",{self.domains_config[domain_id-1]["icontools"]["parent_id"] - parent_id_primary_domain}"

        # Set hardcoded entries
        initial_refinement = not start_from_input_grid

        # Create the ICON gridgen namelist content
        namelist = []

        namelist.append("&gridgen_nml")
        namelist.append(f"  parent_id          = {parent_id}            ! This list defines parent-nest relations")
        namelist.append(f"  initial_refinement = {convert_to_fortran_bool(initial_refinement)}")
        namelist.append("")

        if start_from_input_grid:
            # Input grid settings
            namelist.append(f"  filename = \"/input_grid/{input_grid_filename}\" ")
        else:
            # Base grid settings
            namelist.append(f"  basegrid%grid_root   = {self.globals_config['grid_root']}")
            namelist.append(f"  basegrid%grid_level  = {self.globals_config['grid_level']-1}")  # Subtract 1 because initial_refinement is always on
            namelist.append(f"  basegrid%icopole_lon = {self.globals_config['icopole_lon']}")
            namelist.append(f"  basegrid%icopole_lat = {self.globals_config['icopole_lat']}")
            namelist.append(f"  basegrid%icorotation = {self.globals_config['icorotation']}")
        namelist.append("")

        # Tuning parameters
        namelist.append(f"  lspring_dynamics   = {convert_to_fortran_bool(self.globals_config.get('lspring_dynamics', True))}")
        namelist.append(f"  beta_spring        = {self.globals_config.get('beta_spring', 0.9)}")
        namelist.append(f"  maxit              = {self.globals_config.get('maxit', 2000)}")
        namelist.append(f"  lfixed_boundary    = {convert_to_fortran_bool(self.globals_config.get('lfixed_boundary', True))}")

        if is_version_greater_equal(self.icontools_tag, "icontools-2.8.1"):
            namelist.append(f"  ncells_localize    = {self.globals_config.get('ncells_localize', 350000000)}")

        namelist.append(f"  bdy_indexing_depth = {self.globals_config.get('bdy_indexing_depth', 14)}")
        namelist.append("")
        
        # Set centre and subcentre
        namelist.append(f"  centre    = {self.globals_config.get('centre', 78)}")
        namelist.append(f"  subcentre = {self.globals_config.get('subcentre', 255)}")
        namelist.append("")

        if start_from_input_grid:
            lwrite_parent = (primary_domain_id == 1)

            namelist.append(f"  dom(1)%outfile             = \"{self.request_name}\" ")
            namelist.append(f"  dom(1)%lwrite_parent       = {convert_to_fortran_bool(lwrite_parent)}")
            namelist.append("")

        for domain_id in nesting_group[(1 if start_from_input_grid else 0):]:
            domain_config = self.domains_config[domain_id-1]
            icontools_config = domain_config["icontools"]

            lwrite_parent = (domain_id == 1)

            local_domain_id = domain_id - primary_domain_id + 1

            namelist.append(f"  dom({local_domain_id})%outfile             = \"{self.request_name}\" ")
            namelist.append(f"  dom({local_domain_id})%lwrite_parent       = {convert_to_fortran_bool(lwrite_parent)}")
            namelist.append(f"  dom({local_domain_id})%region_type         = {icontools_config['region_type']}")
            namelist.append(f"  dom({local_domain_id})%number_of_grid_used = {icontools_config.get('number_of_grid_used', 0)}")
            namelist.append("")

            # Circular domain
            if icontools_config["region_type"] == 2:
                namelist.append(f"  dom({local_domain_id})%center_lon = {icontools_config['center_lon']}")
                namelist.append(f"  dom({local_domain_id})%center_lat = {icontools_config['center_lat']}")
                namelist.append(f"  dom({local_domain_id})%radius     = {icontools_config['radius']}")
                namelist.append("")

            # Rectangular domain
            elif icontools_config["region_type"] == 3:
                namelist.append(f"  dom({local_domain_id})%center_lon = {icontools_config['center_lon']}")
                namelist.append(f"  dom({local_domain_id})%center_lat = {icontools_config['center_lat']}")
                namelist.append(f"  dom({local_domain_id})%hwidth_lon = {icontools_config['hwidth_lon']}")
                namelist.append(f"  dom({local_domain_id})%hwidth_lat = {icontools_config['hwidth_lat']}")
                namelist.append("")

                namelist.append(f"  dom({local_domain_id})%lrotate  = {convert_to_fortran_bool(icontools_config.get('lrotate', False))}")
                namelist.append(f"  dom({local_domain_id})%pole_lon = {icontools_config.get('pole_lon', -180.0)}")
                namelist.append(f"  dom({local_domain_id})%pole_lat = {icontools_config.get('pole_lat', 90.0)}")
                namelist.append("")

            # Custom domain defined by expression
            elif icontools_config["region_type"] == 4:
                expression_var_list = icontools_config.get('expression_var', ['', ''])

                namelist.append(f"  dom({local_domain_id})%expression = \"{icontools_config.get('expression', '')}\" ")
                namelist.append(f"  dom({local_domain_id})%expression_var = \"{expression_var_list[0]}\", \"{expression_var_list[1]}\" ")
                namelist.append("")

        namelist.append("/")
        namelist.append("")

        namelist_filepath = os.path.join(self.icontools_dirs[primary_domain_idx], self.icon_gridgen_namelist_filename)

        # Write the namelist content to a file
        with open(namelist_filepath, "w") as file:
            file.write("\n".join(namelist))

        logging.info(f"{LOG_INDENTATION_STR*(logging_indentation_level+1)}ICON gridgen namelist written to \"{namelist_filepath}\".")


    def write_iconsub_namelist(self, domain_id, logging_indentation_level=0):
        logging.info(f"{LOG_INDENTATION_STR*logging_indentation_level}Write ICONSUB namelist for domain {domain_id}.")

        domain_idx = domain_id - 1

        # Set hardcoded entries
        output_type = 5
        lwrite_grid = True
        min_refin_c_ctrl = 1
        max_refin_c_ctrl = 14

        grid_filename = self.grid_filenames[domain_idx]
        grid_filestem, _ = os.path.splitext(grid_filename)
        output_filestem = f"{grid_filestem}_latbc"

        # Create the ICONSUB namelist content
        iconsub_namelist = []

        iconsub_namelist.append("&iconsub_nml")
        iconsub_namelist.append(f"  grid_filename = \"{grid_filename}\" ")
        iconsub_namelist.append(f"  output_type   = {output_type}")
        iconsub_namelist.append(f"  lwrite_grid   = {convert_to_fortran_bool(lwrite_grid)}")
        iconsub_namelist.append("/")
        iconsub_namelist.append("")

        # Create the subarea namelist content
        subarea_namelist = []

        subarea_namelist.append("&subarea_nml")
        subarea_namelist.append(f"  order            = \"{output_filestem}\" ")
        subarea_namelist.append(f"  min_refin_c_ctrl = {min_refin_c_ctrl}")
        subarea_namelist.append(f"  max_refin_c_ctrl = {max_refin_c_ctrl}")
        subarea_namelist.append("/")
        subarea_namelist.append("")

        namelist = iconsub_namelist + subarea_namelist

        namelist_filepath = os.path.join(self.icontools_dirs[domain_idx], self.iconsub_namelist_filenames[domain_idx])

        # Write the namelist content to a file
        with open(namelist_filepath, "w") as file:
            file.write("\n".join(namelist))

        logging.info(f"{LOG_INDENTATION_STR*(logging_indentation_level+1)}ICONSUB (and subarea) namelist written to \"{namelist_filepath}\".")


    def get_icontools_container_command(self, icontools_dir, input_grid_dir=None, unlimited_stack=False):
        if self.use_apptainer:
            container_command = [
                "apptainer", "exec",
                "--pwd", "/work",
                "--env", "LD_LIBRARY_PATH=/home/dwd/software/lib",
                "--bind", f"{icontools_dir}:/work"
            ]

            if input_grid_dir is not None:
                container_command.extend([
                    "--bind", f"{input_grid_dir}:/input_grid"
                ])

            container_command.append(self.icontools_container_image)

            if unlimited_stack:
                logging.warning( "Unlimited stack size requested for ICON Tools container. However, Apptainer "
                                 "inherits stack size from the host shell. You should set it manually before "
                                 "running Zonda with \"ulimit -s ulimited\". You risk segmentation faults otherwise!" )
        else:
            container_command = [
                "podman", "run",
                "--init", "--label", f"zonda.workspace={self.workspace_path}",  # Necessary to kill processes inside the container when stopping a Zonda request
                "-t",
                "-u", "0",
                "-w", "/work",
                "-e", "LD_LIBRARY_PATH=/home/dwd/software/lib",
                "-v", f"{icontools_dir}:/work"
            ]

            if input_grid_dir is not None:
                container_command.extend([
                    "-v", f"{input_grid_dir}:/input_grid"
                ])

            if unlimited_stack:
                container_command.extend([
                    "--ulimit", "stack=-1"
                ])

            container_command.append(self.icontools_container_image)

        return container_command


    def run_icon_gridgen(self, icontools_dir, input_grid_dir=None, logging_indentation_level=0):
        logging.info(f"{LOG_INDENTATION_STR*logging_indentation_level}Run ICON gridgen.")

        container_command = self.get_icontools_container_command(icontools_dir, input_grid_dir=input_grid_dir)

        shell_command(
            *container_command,
            f"/home/dwd/icontools/icongridgen",
            "--nml", f"/work/{self.icon_gridgen_namelist_filename}",
            logging_indentation_level=logging_indentation_level+1
        )


    def run_iconsub(self, domain_idx, icontools_dir, input_grid_dir=None, logging_indentation_level=0):
        logging.info(f"{LOG_INDENTATION_STR*logging_indentation_level}Run ICONSUB.")

        container_command = self.get_icontools_container_command(icontools_dir, input_grid_dir=input_grid_dir, unlimited_stack=True)

        shell_command(
            *container_command,
            f"/home/dwd/icontools/iconsub",
            "-vv",
            "--nml", f"/work/{self.iconsub_namelist_filenames[domain_idx]}",
            logging_indentation_level=logging_indentation_level+1
        )


    def get_input_grid_path(self, domain_id, logging_indentation_level=0):
        logging.info(f"{LOG_INDENTATION_STR*logging_indentation_level}Retrieve path to input ICON grid for domain {domain_id}.")

        domain_idx = domain_id - 1
        domain_config = self.domains_config[domain_idx]
        input_grid_config = domain_config["input_grid"]

        input_grid_path = input_grid_config.get("filepath")
        if not input_grid_path:
            input_grid_institution = input_grid_config.get("institution")
            input_grid_filename = input_grid_config.get("filename")

            if input_grid_institution and input_grid_filename:
                input_grid_path = os.path.join(self.institution_input_grids_dir, input_grid_institution, input_grid_filename)
            else:
                logging.error( f"Could not retrieve the input grid for domain {domain_id} due to lack of information!\n"
                               f"{LOG_PADDING_ERROR}Please provide at least one of the following:\n"
                               f"{LOG_PADDING_ERROR}  (1) A valid path to the input grid file (via the \"filepath\" entry).\n"
                               f"{LOG_PADDING_ERROR}  (2) A valid institution and grid file name pair (via the \"institution\" and \"filename\" entries)." )
                raise KeyError(f"No details to the input grid provided for domain {domain_id}!")

        return os.path.abspath(input_grid_path)


    def generate_icon_grids(self, nesting_group, logging_indentation_level=0):
        logging.info(f"{LOG_INDENTATION_STR*logging_indentation_level}Generate/retrieve ICON grids.")

        primary_domain_id = nesting_group[0]
        primary_domain_idx = primary_domain_id - 1

        icontools_dir = self.icontools_dirs[primary_domain_idx]

        primary_grid_source = self.grid_sources[primary_domain_idx]
        match primary_grid_source:

            case "icontools":
                self.write_icon_gridgen_namelist(nesting_group, logging_indentation_level=logging_indentation_level+1)

                self.run_icon_gridgen(icontools_dir, logging_indentation_level=logging_indentation_level+1)

                for domain_id in nesting_group:
                    domain_idx = domain_id - 1

                    self.grid_dirs[domain_idx] = icontools_dir
                    self.grid_filenames[domain_idx] = f"{self.request_name}_{domain_label(domain_id)}.nc"

            case "input_grid":
                input_grid_path = self.get_input_grid_path(primary_domain_id, logging_indentation_level=logging_indentation_level+1)

                if os.path.isfile(input_grid_path):
                    self.grid_dirs[primary_domain_idx] = os.path.dirname(input_grid_path)
                    self.grid_filenames[primary_domain_idx] = os.path.basename(input_grid_path)
                else:
                    logging.error( f"The input grid provided for domain {primary_domain_id} does not exist: \"{input_grid_path}\". "
                                   f"Please provide a valid path." )
                    raise FileNotFoundError(f"\"{input_grid_path}\" not found!")

                # Only input grid
                if len(nesting_group) == 1:
                    logging.info( f"{LOG_INDENTATION_STR*(logging_indentation_level+1)}"
                                  f"An input grid was provided for domain {primary_domain_id} at \"{input_grid_path}\" "
                                  f"and the generation of additional nests was not requested, thus the grid "
                                  f"generation step is skipped for domain {primary_domain_id}! "
                                  f"For this reason the \"globals\" and \"icontools_tag\" entries in the JSON "
                                  f"config are ignored." )

                # Input grid plus generated nests
                else:
                    logging.info( f"{LOG_INDENTATION_STR*(logging_indentation_level+1)}"
                                  f"An input grid was provided for domain {primary_domain_id} at \"{input_grid_path}\" "
                                  f"and the generation of additional nests was requested. "
                                  f"Starting the generation of nests." )

                    input_grid_dir = self.grid_dirs[primary_domain_idx]
                    input_grid_filename = self.grid_filenames[primary_domain_idx]

                    self.write_icon_gridgen_namelist(nesting_group, input_grid_filename=input_grid_filename, logging_indentation_level=logging_indentation_level+2)

                    self.run_icon_gridgen(icontools_dir, input_grid_dir=input_grid_dir, logging_indentation_level=logging_indentation_level+2)

                    # Note that the domains are traversed in reverse to avoid renaming a file to something that already
                    # exists. E.g., if DOM02 is renamed to DOM03, but DOM03 already exists as a "local domain", then it
                    # will get replaced and subsequently the new DOM03 (which is not local) will get renamed to DOM04
                    # and so on.
                    for local_domain_id, domain_id in reversed(list(enumerate(nesting_group[1:], start=2))):
                        domain_idx = domain_id - 1

                        self.grid_dirs[domain_idx] = icontools_dir
                        self.grid_filenames[domain_idx] = f"{self.request_name}_{domain_label(domain_id)}.nc"

                        current_local_grid_filestem = f"{self.request_name}_{domain_label(local_domain_id)}"

                        # Rename grid files output from ICON Tools, because the domain label refers to the local_domain_id
                        os.rename( os.path.join(self.grid_dirs[domain_idx], current_local_grid_filestem + ".nc"),
                                   os.path.join(self.grid_dirs[domain_idx], self.grid_filenames[domain_idx]) )

                        # Remove extension from current grid filename
                        current_grid_filestem, _ = os.path.splitext(self.grid_filenames[domain_idx])

                        os.rename( os.path.join(self.grid_dirs[domain_idx], current_local_grid_filestem + ".html"),
                                   os.path.join(self.grid_dirs[domain_idx], current_grid_filestem + ".html") )

            case _:
                logging.error("No valid grid generation method could be selected!")
                raise ValueError(f"Invalid grid generation method: \"primary_grid_source\"!")


    def generate_latlon_grids(self, nesting_group, output_data_dir, logging_indentation_level=0):

        for domain_id in nesting_group:
            domain_idx = domain_id - 1
            domain_config = self.domains_config[domain_idx]

            logging.info(f"{LOG_INDENTATION_STR*logging_indentation_level}Generation of lat-lon grid for domain {domain_id}.")

            if self.grid_sources[domain_idx] == "icontools":
                icontools_config = domain_config["icontools"]

                # Only rectangular domains are supported
                if icontools_config["region_type"] == 3:
                    lrotate = icontools_config.get("lrotate", False)

                    center_lat = icontools_config["center_lat"]
                    center_lon = icontools_config["center_lon"]
                    hwidth_lat = icontools_config["hwidth_lat"]
                    hwidth_lon = icontools_config["hwidth_lon"]

                    n = self.globals_config["grid_root"]
                    k = self.globals_config["grid_level"] + domain_idx
                    grid_spacing = compute_resolution_from_rnbk(n, k)

                    output_data_domain_dir = os.path.join(output_data_dir, domain_label(domain_id))
                    grid_filename_base = self.grid_filenames[domain_idx].removesuffix(".nc")
                    latlon_grid_filename_suffix = "_rotated" if lrotate else ""
                    latlon_grid_filepath = os.path.join(output_data_domain_dir, f"{grid_filename_base}_latlon{latlon_grid_filename_suffix}.nc")

                    if lrotate:
                        pole_lat = icontools_config["pole_lat"]
                        pole_lon = icontools_config["pole_lon"]

                        create_rotated_grid( grid_spacing = grid_spacing,
                                             center_lat = center_lat,
                                             center_lon = center_lon,
                                             hwidth_lat = hwidth_lat,
                                             hwidth_lon = hwidth_lon,
                                             pole_lat = pole_lat,
                                             pole_lon = pole_lon,
                                             ncells_boundary = 0,
                                             output_path = latlon_grid_filepath )

                        logging.info(f"{LOG_INDENTATION_STR*(logging_indentation_level+1)}Rotated lat-lon grid for domain {domain_id} stored in \"{latlon_grid_filepath}\".")
                    else:
                        create_latlon_grid( grid_spacing = grid_spacing,
                                            center_lat = center_lat,
                                            center_lon = center_lon,
                                            hwidth_lat = hwidth_lat,
                                            hwidth_lon = hwidth_lon,
                                            ncells_boundary = 0,
                                            output_path = latlon_grid_filepath )

                        logging.info(f"{LOG_INDENTATION_STR*(logging_indentation_level+1)}Lat-lon grid for domain {domain_id} stored in \"{latlon_grid_filepath}\".")
                else:
                    logging.warning(f"Domain {domain_id} is not rectangular (i.e., region_type = 3). Skipping generation of lat-lon grid!")
            else:
                logging.warning(f"An input grid was provided for domain {domain_id}. Skipping generation of lat-lon grid!")


    def generate_lateral_boundary(self, nesting_group, logging_indentation_level=0):
        logging.info(f"{LOG_INDENTATION_STR*logging_indentation_level}Generate lateral boundary for ICON grids.")

        for domain_id in nesting_group:
            domain_idx = domain_id - 1

            if self.grid_sources[domain_idx] == "icontools":
                region_type = self.domains_config[domain_idx]["icontools"]["region_type"]

                if region_type != 1 and region_type != 4:
                    self.write_iconsub_namelist(domain_id, logging_indentation_level=logging_indentation_level+1)

                    self.run_iconsub(domain_idx, self.icontools_dirs[domain_idx], logging_indentation_level=logging_indentation_level+1)
                else:
                    logging.warning(f"Domain {domain_id} is either global (i.e. region_type = 1) or custom (i.e. region_type = 4). Skipping generation of lateral boundary!")
            else:
                logging.warning(f"An input grid was provided for domain {domain_id}. Skipping generation of lateral boundary!")
